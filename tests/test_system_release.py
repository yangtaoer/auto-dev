from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4


class SystemReleaseTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app import db, main
        from app.services import system_release

        self.db, self.service = db, system_release
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = main.settings
        overrides = {
            'data_dir': folder, 'worker_enabled': False, 'seed_demo': True, 'redis_url': '',
            'runner_token': 'system-release-test-token', 'environment': 'development',
            'task_admin_email': 'release-admin@example.invalid;RELEASE-ADMIN@example.invalid', 'smtp_host': '',
        }
        original = {key: getattr(settings, key) for key in overrides}
        for key, value in overrides.items():
            object.__setattr__(settings, key, value)
        self.addCleanup(lambda: [object.__setattr__(settings, key, value) for key, value in original.items()])
        db.init_db()
        with db.transaction() as conn:
            conn.execute("UPDATE projects SET name='测试发布系统', simulation_mode=0, runner_id='test-runner'")
            db._seed_user(conn, 'pm2', '第二位项目经理', 'pm2@example.invalid', 'pm', 'test-user-secret')
        self.project = db.row('SELECT * FROM projects')
        self.actor = db.row("SELECT * FROM users WHERE username='pm'")
        self.admin = db.row("SELECT * FROM users WHERE role='admin'")
        self.other = db.row("SELECT * FROM users WHERE username='pm2'")
        self.client = self.enterContext(TestClient(main.app))
        self.authenticate(self.actor)
        self.path = '/api/system-releases'
        self.runner_path = '/api/runner/system-releases'
        self.headers = {'Authorization': 'Bearer system-release-test-token', 'X-AutoDev-Runner-Id': 'test-runner'}
        self.plan = {
            'sha256': 'a' * 64, 'branches': ['dev', 'release-ui'], 'delivery_definitions': [101, 102],
            'test_definitions': [102], 'tfs_auto_deploy': False, 'integrity_required': False,
        }
        response = self.client.post('/api/runner/heartbeat', headers=self.headers, json={
            'runner_id': 'test-runner', 'system_release_targets': {self.project['project_key']: self.plan},
        })
        self.assertEqual(response.status_code, 200, response.text)

    def authenticate(self, actor):
        token, _ = self.db.create_session(actor['id'])
        self.client.cookies.set('autodev_session', token)

    def queue(self, **overrides):
        return self.client.post(self.path, json={
            'id': str(uuid4()), 'project_id': self.project['id'], 'plan_sha256': self.plan['sha256'], **overrides,
        })

    def remote_claim(self, token):
        response = self.client.post(self.runner_path + '/claim', headers=self.headers, json={
            'runner_id': 'test-runner', 'claim_token': token,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['job']

    def test_pm_and_admin_menu_and_access_with_no_work_item(self):
        self.assertIn('data-view="system-releases"', self.client.get('/').text)
        overview = self.client.get(self.path).json()
        self.assertEqual(overview['projects'][0]['branches'], ['dev', 'release-ui'])
        self.assertEqual(overview['projects'][0]['environment'], '14 测试环境')
        self.assertEqual(self.queue(plan_sha256='b' * 64).status_code, 409)
        self.assertEqual(self.queue(work_item_id=123).status_code, 422)
        response = self.queue()
        self.assertEqual(response.status_code, 201, response.text)
        identifier = response.json()['release']['id']
        self.assertEqual(self.db.row('SELECT COUNT(*) AS n FROM delivery_requests')['n'], 0)
        self.assertEqual(self.db.row('SELECT COUNT(*) AS n FROM request_intakes')['n'], 0)
        self.authenticate(self.admin)
        self.assertIn('data-view="system-releases"', self.client.get('/').text)
        self.assertEqual(self.client.get(f'{self.path}/{identifier}').status_code, 200)
        self.authenticate(self.other)
        self.assertEqual(self.client.get(self.path).json()['releases'], [])
        self.assertEqual(self.client.get(f'{self.path}/{identifier}').status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.queue().status_code, 401)

    def test_concurrent_requests_and_retried_claims_are_idempotent(self):
        def submit(actor):
            try:
                return self.service.queue(actor, str(uuid4()), self.project['id'], self.plan['sha256'])
            except RuntimeError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [job for job in pool.map(submit, [self.actor, self.other]) if job]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        owner = self.actor if self.service.workspace(self.actor)['releases'] else self.other
        retried = self.service.queue(owner, job['id'], self.project['id'], self.plan['sha256'])
        self.assertEqual(retried, job)
        token = str(uuid4())
        self.assertEqual(self.remote_claim(token)['id'], job['id'])
        self.assertEqual(self.remote_claim(token)['id'], job['id'])
        self.assertIsNone(self.remote_claim(str(uuid4())))
        self.assertEqual(self.client.patch(self.runner_path + '/' + job['id'], headers=self.headers, json={
            'runner_id': 'test-runner', 'claim_token': str(uuid4()), 'status': 'succeeded',
        }).status_code, 403)

    @staticmethod
    def build(definition, *, deployed=False):
        result = {
            'buildId': definition + 1000, 'definitionId': definition, 'purpose': 'delivery',
            'pipelineName': f'构建 {definition}', 'result': 'succeeded', 'expectedArtifactFound': True,
            'artifactsUrl': 'https://tfs.example.invalid/artifacts', 'resultsUrl': 'https://tfs.example.invalid/build',
        }
        if deployed:
            result['deployment14'] = {'eligible': True, 'status': 'deployed', 'buildId': result['buildId']}
        return result

    def test_executor_reports_all_deliveries_and_records_verified_test_deployment(self):
        from app.services import system_release_runner
        from app.store import RemoteStore
        import httpx

        identifier = self.queue().json()['release']['id']
        adapter = RemoteStore('http://testserver', 'system-release-test-token', 'test-runner')
        headers = adapter.client.headers.copy()
        adapter.close()

        def dispatch(request):
            response = self.client.request(request.method, request.url.path, headers=dict(request.headers), content=request.content)
            return httpx.Response(response.status_code, content=response.content, headers=dict(response.headers))

        adapter.client = self.enterContext(httpx.Client(
            base_url='http://testserver', headers=headers, transport=httpx.MockTransport(dispatch),
        ))
        job = adapter.claim_system_release()
        self.assertEqual(job['id'], identifier)

        def run(name, **kwargs):
            self.assertEqual(name, self.project['name'])
            self.assertEqual(kwargs['expected_plan_sha256'], self.plan['sha256'])
            instance.call_args.kwargs['on_progress']('build 1101: status=inProgress result=None')
            instance.call_args.kwargs['on_progress']('产物校验：正在校验 Build #1101')
            instance.call_args.kwargs['on_progress']('部署验证：正在核对 Build #1102')
            return {'deliveries': [self.build(101), self.build(102, deployed=True)]}

        with patch.object(system_release_runner, 'TfsPipelineReleaseService') as instance:
            instance.return_value.run.side_effect = run
            system_release_runner.execute(adapter, job, threading.Event())
        release = self.client.get(f'{self.path}/{identifier}').json()['release']
        self.assertEqual(release['status'], 'succeeded')
        self.assertEqual([build['id'] for build in release['builds']], [1101, 1102])
        self.assertIn('正在构建', release['output'][1]['message'])

    def test_artifacts_alone_do_not_prove_configured_deployment(self):
        identifier = self.queue().json()['release']['id']
        job = self.remote_claim(str(uuid4()))
        response = self.client.patch(self.runner_path + '/' + identifier, headers=self.headers, json={
            'runner_id': 'test-runner', 'claim_token': job['claim_token'], 'status': 'succeeded',
            'result': {'deliveries': [self.build(101), self.build(102)]},
        })
        self.assertEqual(response.json()['status'], 'failed')
        release = self.client.get(f'{self.path}/{identifier}').json()['release']
        self.assertIn('部署回执', release['error_message'])

    def test_completion_queues_one_email_per_recipient_and_links_to_the_release(self):
        from app.services import system_release_mail
        from app.services.delivery import Mailer

        identifier = self.queue().json()['release']['id']
        job = self.remote_claim(str(uuid4()))
        payload = {
            'runner_id': 'test-runner', 'claim_token': job['claim_token'], 'status': 'succeeded',
            'result': {'deliveries': [self.build(101), self.build(102, deployed=True)]},
        }
        for _ in range(2):
            response = self.client.patch(self.runner_path + '/' + identifier, headers=self.headers, json=payload)
            self.assertEqual(response.json()['status'], 'succeeded')
        mailer = Mailer()
        with patch.object(mailer, 'send') as sender, ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: system_release_mail.send_next(mailer), range(4)))
            while system_release_mail.send_next(mailer):
                pass
        recipients = [call.kwargs['to'][0] for call in sender.call_args_list]
        self.assertCountEqual(recipients, [self.actor['email'], 'release-admin@example.invalid'])
        for call in sender.call_args_list:
            message = mailer.build_message(**call.kwargs)
            self.assertIn('发版成功', message['Subject'])
            self.assertNotIn('TFS #', message.as_string())
            self.assertIn(f'?release={identifier}', call.kwargs['text_body'])
            self.assertIn('查看发版详情', call.kwargs['html_body'])
        self.assertEqual(self.db.row("SELECT COUNT(*) n FROM system_release_emails WHERE status='sent'")['n'], 2)
        self.client.cookies.clear()
        response = self.client.get(f'/?release={identifier}', follow_redirects=False)
        self.assertEqual(response.headers['location'], f'/login?release={identifier}')

    def test_same_requester_and_admin_email_is_sent_once_with_failure_result(self):
        from app.config import settings
        from app.services import system_release_mail
        from app.services.delivery import Mailer

        object.__setattr__(settings, 'task_admin_email', self.actor['email'].upper())
        identifier = self.queue().json()['release']['id']
        job = self.remote_claim(str(uuid4()))
        self.client.patch(self.runner_path + '/' + identifier, headers=self.headers, json={
            'runner_id': 'test-runner', 'claim_token': job['claim_token'], 'status': 'failed',
            'error': '测试构建失败',
        })
        mailer = Mailer()
        with patch.object(mailer, 'send') as sender:
            self.assertTrue(system_release_mail.send_next(mailer))
            self.assertFalse(system_release_mail.send_next(mailer))
        self.assertEqual(sender.call_args.kwargs['to'], [self.actor['email']])
        self.assertIn('发版失败', sender.call_args.kwargs['subject'])
        self.assertIn('测试构建失败', sender.call_args.kwargs['text_body'])

    def test_serializes_with_requirement_releases_and_marks_lost_claim_interrupted(self):
        from app.services import release_coordination

        def requirement(number):
            identifier = self.db.create_delivery_request(
                self.project, self.actor['id'], number, self.project['delivery_mode'], [],
            )
            self.db.update_request(identifier, status='delivering')
            return identifier

        regular = requirement(801200)
        decision = release_coordination.claim(regular, 'regular-first')
        self.assertEqual(decision['action'], 'run')
        identifier = self.queue().json()['release']['id']
        self.assertIsNone(self.remote_claim(str(uuid4())))
        release_coordination.finish(regular, decision['batch_id'], {})
        self.db.update_request(regular, status='delivered')
        job = self.remote_claim(str(uuid4()))
        self.assertEqual(job['id'], identifier)
        next_regular = requirement(801201)
        self.assertEqual(release_coordination.claim(next_regular)['action'], 'wait')
        with self.db.transaction() as conn:
            conn.execute("UPDATE system_releases SET lease_until='2000-01-01T00:00:00+00:00'")
        self.assertEqual(release_coordination.claim(next_regular)['action'], 'run')
        self.assertIsNone(self.remote_claim(job['claim_token']))
        self.assertEqual(self.client.get(f'{self.path}/{identifier}').json()['release']['status'], 'interrupted')
        self.assertEqual(self.db.row('SELECT COUNT(*) n FROM system_release_emails WHERE release_id=?', (identifier,))['n'], 2)

    def test_changed_catalog_is_rejected_before_any_live_build_request(self):
        from app.services import tfs_pipeline_runner as pipeline

        configured = {'projects': [{'standardName': self.project['name'], 'pipelines': [{
            'purpose': 'delivery', 'definitionId': 101, 'sourceBranch': 'refs/heads/changed',
        }]}]}
        argv = ['run_tfs_pipeline.py', '--project-name', self.project['name'], '--confirm-run',
                '--expected-plan-sha256', self.plan['sha256']]
        with patch.object(sys, 'argv', argv), patch.object(pipeline, 'load_json', return_value=configured), \
                patch.object(pipeline, 'test_environment_targets', return_value={}), \
                patch.object(pipeline, 'TfsBuildClient') as client:
            self.assertEqual(pipeline.main(), 1)
        client.assert_not_called()
