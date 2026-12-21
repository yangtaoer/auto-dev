import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.services import deployment_sql14 as delivery
from app.services import sql14_remote as remote
from app.services.delivery_sql import SQL_BUNDLE_NAME, bundle_delivery_sql
from app.services.sql14_policy import Source, Sql14Error, plan, sources, REGIONS


class SqlPolicyTests(unittest.TestCase):
    def test_schemas_and_literal_semicolons(self):
        for area, (biz, auth) in REGIONS.items():
            forward = Source("business/01.sql", "", """-- an instruction; no data
                INSERT INTO ${BIZ_SCHEMA}.DEMO(ID,NAME) VALUES(1,'can''t; -- split');
                /* not a statement ; */ UPDATE ${SCHEMA_THCLOUD}.T_ROLE SET X=1 WHERE ID=2;
                SELECT COUNT(*) FROM DUAL;""")
            files, ignored = plan([forward], area)
            self.assertFalse(ignored)
            self.assertEqual(len(files[0]["statements"]), 2)
            self.assertIn(biz + ".DEMO", files[0]["statements"][0][1])
            self.assertIn(auth + ".T_ROLE", files[0]["statements"][1][1])

    def test_rollback_check_and_alternatives_never_run(self):
        rollback = "DELETE FROM CQ_OPCARD.T WHERE ID=22;"
        skip = [Source(n, "", rollback) for n in ("x/rollback.sql", "x/a_rollback_03.sql",
                "x/R3.4.0__undo.sql", "x/check.sql", "x/回退.sql", "x/rollback/r2.sql")]
        skip += [Source("older.sql", "独立回退至v1路径", rollback),
                 Source("alternative.sql", "", "-- autodev14: skip\n" + rollback)]
        self.assertEqual(plan(skip, "cq"), ([], [s.name for s in skip]))
        with self.assertRaises(Sql14Error):
            plan([Source("install.sql", "", rollback), Source("upgrade.sql", "", rollback)], "cq")

    def test_rejects_different_project_and_unsafe_batches(self):
        for bad in ["UPDATE OTHER.T SET V=1 WHERE ID=1", "DELETE FROM T", "DELETE FROM T WHERE 1=1",
                    "DROP TABLE CQ_OPCARD.OLD", "GRANT DBA TO D", "TRUNCATE TABLE X",
                    "UPDATE T SET N=(SELECT V FROM OTHER.T) WHERE ID=1",
                    "INSERT INTO X(V) VALUES (some_func('x'))", "CALL BAD()",
                    "INSERT INTO X VALUES ('bad)", "INSERT INTO X VALUES (1); /*",
                    "COMMENT ON COLUMN OTHER.T.X IS 'a'", "CREATE TABLE T (ID INT)",
                    "ALTER TABLE T DROP COLUMN ID", "BEGIN DELETE FROM T; END;",
                    "INSERT INTO ${UNKNOWN}.T VALUES(1)", "UPDATE X@LINK SET V=2 WHERE ID=1"]:
            with self.subTest(bad=bad), self.assertRaises(Sql14Error):
                plan([Source("change.sql", "", "INSERT INTO T VALUES(1);\n" + bad)], "cq")

    def test_typical_online_stat_ddl(self):
        sql = """CREATE TABLE CQ_OPCARD.T_CHILD (ID VARCHAR(36) PRIMARY KEY,
        FOREIGN KEY (ID) REFERENCES CQ_OPCARD.T_MAIN(ID));
        CREATE INDEX IX_TEST ON CQ_OPCARD.T_CHILD(ID);
        COMMENT ON COLUMN CQ_OPCARD.T_CHILD.ID IS '业务编号';
        ALTER TABLE CQ_OPCARD.T_CHILD ADD (SIGNED_AT DATETIME);
        COMMENT ON COLUMN CQ_OPCARD.T_CHILD.SIGNED_AT IS '时间';"""
        self.assertEqual(len(plan([Source("ddl.sql","",sql)],"cq")[0][0]["statements"]),5)
        with self.assertRaises(Sql14Error):
            plan([Source("ddl.sql","",sql)],"sd")

    def test_prefers_original_sources_then_bundle_with_purposes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"r1"
            (folder/"sql"/"repo").mkdir(parents=True)
            parts = [("repo/01.sql","正向","INSERT INTO X VALUES (4);"),
                     ("repo/02.sql","回退","DELETE FROM X WHERE ID=4;")]
            (folder/SQL_BUNDLE_NAME).write_text(bundle_delivery_sql(parts), encoding="utf8")
            detail = {"id":"r1","artifacts":[{"name":SQL_BUNDLE_NAME,"kind":"sql"}]}
            result = sources(detail,Path(tmp),20480)
            self.assertEqual(len(result),2)
            self.assertEqual(plan(result,"cq")[1],["repo/02.sql"])
            (folder/"sql"/"repo/01.sql").write_text(parts[0][2],encoding="utf8")
            detail["artifacts"].append({"name":"repo/01.sql","kind":"sql"})
            self.assertEqual(len(sources(detail,Path(tmp),20480)),1)
            detail["artifacts"].append({"name":"../bad.sql","kind":"sql"})
            with self.assertRaises(Sql14Error):
                sources(detail,Path(tmp),20480)


class LedgerTests(unittest.TestCase):
    def test_failure_keeps_ddl_boundary_and_retries_dml_group_only_once(self):
        files = [dict(sha256="a",statements=[["ddl","create"],["dml","insert"],["dml","update"]])]
        ledger = {}
        save = Mock()
        send = Mock(side_effect=["OK 0", "FAIL 1 -5506", "OK 2"])
        with self.assertRaisesRegex(remote.ApplyError, "5506"):
            remote.execute_groups(files, ledger, save, send, 1)
        self.assertEqual(ledger["a"]["done"],1)
        self.assertEqual(remote.execute_groups(files, ledger, save, send, 1)["statements"],2)
        self.assertEqual(remote.execute_groups(files, ledger, save, send, 2),{"reused":1})
        self.assertEqual(send.call_count,3)
        self.assertEqual(send.call_args.args[0],["insert","update"])

    def test_lost_reply_fails_closed(self):
        files = [dict(sha256="a",statements=[["dml","insert"]])]
        ledger = {}
        send = Mock(return_value="")
        for _ in range(2):
            with self.assertRaises(remote.ApplyError):
                remote.execute_groups(files, ledger, Mock(), send, 1)
        send.assert_called_once()

    def test_sql_payload_is_not_part_of_receipts(self):
        ledger = {}
        saved = []
        remote.execute_groups([dict(sha256="a",statements=[["dml","private example"]])],ledger,
                              lambda data: saved.append(json.dumps(data)),Mock(return_value="OK 1"),1)
        self.assertTrue(saved)
        self.assertNotIn("private example","".join(saved))


class HookTests(unittest.TestCase):
    def setUp(self):
        self.worker = Mock()
        self.project = {"project_key":"chongqing-dispatch-network-command"}
        self.build = {"tfsProject":"DCS","definitionId":6119,"buildId":42,"result":"succeeded",
            "expectedArtifactFound":True,"artifactValid":True,"purpose":"delivery",
            "buildProfile":"chongqing","sourceBranch":"refs/heads/chongqing",
            "repository":"dcsd-springboot-starter","expectedArtifact":"drop",
            "artifactsUrl":"http://dev.tellhowsoft.com/DefaultCollection/DCS/_build/results?buildId=42&view=artifacts",
            "deployment14":{"eligible":True,"directory":"cq","status":"deployed","buildId":42,
                "applicationUrl":"http://192.168.101.14:28136/netorder/","packageSha256":"a"*64,
                "runtime":{"health":"healthy","httpStatus":200,"actualPackageSha256":"a"*64}}}
        self.detail={"id":"abc","policy_snapshot":self.project,"delivery_options":["auto_release"],
                     "artifacts":[dict(kind="release_artifact",external_url=self.build["artifactsUrl"]),
                                  dict(kind="sql",name="repo/change.sql")],
                     "events":[{"event_type":"release.completed","metadata":self.build}]}
        self.config = {"excludedProjects":[],"projects":[{"standardName":"重庆网络发令","definitionId":6119,
                        "directory":"cq","profile":"chongqing"}]}
        for name, value in (("app.services.netorder_14.read_config",self.config),
                            ("app.services.deployment_sql14.sources",[Source("repo/change.sql","","INSERT INTO T VALUES (2)")])):
            p = patch(name,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p=patch.object(delivery,"remote_apply",return_value={"applied":1,"statements":1})
        self.remote=p.start()
        self.addCleanup(p.stop)

    def apply(self, **kw):
        return delivery.deploy_sql(self.worker,"abc",self.detail,self.project,**kw)

    def test_after_verified_deploy_shared_receipt_and_retry(self):
        self.apply()
        self.detail["events"]=[dict(event_type="release.shared",metadata=json.dumps({"result":self.build}))]
        self.apply()
        self.build["deployment14"]["status"]="already-current"
        self.apply(result=self.build)
        self.assertEqual(self.remote.call_count,3)
        self.assertEqual(self.remote.call_args.args[0]["schemas"],REGIONS["cq"])
        self.assertNotIn("INSERT INTO T",repr(self.worker.store.add_event.call_args_list))

    def test_no_target_no_release_no_execution(self):
        for change in ({"simulation_mode":True},{"project_key":"irrelevant"}):
            delivery.deploy_sql(self.worker,"abc",self.detail,{**self.project,**change})
        self.detail["delivery_options"]=[]
        self.apply()
        self.remote.assert_not_called()

    def test_wrong_release_never_executes(self):
        for change in ({"directory":"sd"},{"buildId":41},{"status":"blocked"},{"packageSha256":"b"*64}):
            build=copy.deepcopy(self.build)
            build["deployment14"].update(change)
            with self.subTest(change=change), self.assertRaises(Sql14Error):
                self.apply(result=build)
        self.remote.assert_not_called()

    def test_non_success_sql_blocks_sync_and_can_resume(self):
        self.remote.side_effect=Sql14Error("数据库连接失败")
        with self.assertRaises(Sql14Error):
            self.apply()
        last=self.worker.store.add_event.call_args
        self.assertEqual(last.args[1],"release.failed")
        self.assertTrue(last.kwargs["metadata"]["deployment14"]["sqlFailed"])

    def test_empty_plan_does_not_open_ssh(self):
        with patch.object(delivery,"sources",return_value=[]):
            self.apply()
        self.remote.assert_not_called()
