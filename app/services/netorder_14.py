"""Deploy complete official network-command artifacts to the user's server 14."""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent if HERE.name == 'scripts' else Path.home() / '.codex/skills/tfs-run-pipeline'
DEFAULT_CONFIG = SKILL / 'references/netorder-14.json'


def read_config(path=DEFAULT_CONFIG):
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    if (config['host'], config['sshPort'], config['root'], config['sshUser']) != (
            '192.168.101.14', 20020, '/home/czp/netorder', 'root'):
        raise ValueError('This deployer is bound to server 14 and /home/czp/netorder')
    return config


def target_for(project, pipeline, config):
    name = str(project.get('standardName', ''))
    if name in config['excludedProjects']:
        return None, 'excluded-project'
    matches = [p for p in config['projects'] if p['standardName'] == name]
    if not matches:
        return None, 'not-a-mapped-network-command-project'
    if len(matches) != 1:
        raise ValueError('Duplicate server 14 project mapping')
    target = dict(matches[0])
    if (name == '重庆网络发令' or target['profile'] == 'chongqing'
            or target['directory'] == 'cq' or target['definitionId'] == 6119):
        if (name, target['directory'], target['profile'], target['definitionId']) != (
                '重庆网络发令', 'cq', 'chongqing', 6119):
            raise ValueError('Conflicting Chongqing mapping')
        if (pipeline.get('sourceBranch') != 'refs/heads/chongqing'
                or pipeline.get('repository') != 'dcsd-springboot-starter'
                or (pipeline.get('artifactName') or pipeline.get('expectedArtifact')) != 'drop'):
            return None, 'not-the-registered-chongqing-delivery'
    if target.get('deferredByUser'):
        return None, 'temporarily-deferred-by-user-20261030'
    if (pipeline.get('purpose') != 'delivery' or pipeline.get('tfsProject') != 'DCS'
            or int(pipeline.get('definitionId', 0)) != target['definitionId']
            or pipeline.get('buildProfile') != target['profile']):
        return None, 'not-the-registered-application-delivery'
    if not re.fullmatch(r'[a-z][a-z0-9_-]*', target['directory']):
        raise ValueError('Invalid mapped project directory')
    return target, None


class Credential(ctypes.Structure):
    _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD),
                ('TargetName', wintypes.LPWSTR), ('Comment', wintypes.LPWSTR),
                ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
                ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)), ('Persist', wintypes.DWORD),
                ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]


def credential_api():
    if os.name != 'nt':
        raise RuntimeError('Set NETORDER_SSH_PASSWORD or NETORDER_SSH_KEY_FILE on this machine')
    api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(ctypes.POINTER(Credential))]
    api.CredReadW.restype = wintypes.BOOL
    api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    return api


def ssh_password():
    if os.environ.get('NETORDER_SSH_PASSWORD'):
        return os.environ['NETORDER_SSH_PASSWORD']
    api, pointer = credential_api(), ctypes.POINTER(Credential)()
    if not api.CredReadW(read_config()['credentialTarget'], 1, 0, ctypes.byref(pointer)):
        raise RuntimeError('Server 14 credential missing; supply NETORDER_SSH_PASSWORD privately')
    try:
        if pointer.contents.UserName != 'root':
            raise RuntimeError('Stored server 14 username is not root')
        return ctypes.string_at(pointer.contents.CredentialBlob,
                                pointer.contents.CredentialBlobSize).decode('utf-16-le')
    finally:
        api.CredFree(pointer)


def store_credential():
    password = os.environ.get('NETORDER_SSH_PASSWORD')
    if not password:
        raise RuntimeError('Supply NETORDER_SSH_PASSWORD privately before storing the credential')
    api = credential_api()
    raw = password.encode('utf-16-le')
    blob = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    value = Credential(Type=1, TargetName=read_config()['credentialTarget'], UserName='root',
                       CredentialBlobSize=len(raw), CredentialBlob=blob, Persist=2)
    if not api.CredWriteW(ctypes.byref(value), 0):
        raise RuntimeError('Could not save the server 14 credential')


class Server:
    def __init__(self, config):
        import paramiko
        self.config = config
        self.client = paramiko.SSHClient()
        self.client.load_system_host_keys()
        known_hosts = SKILL.parent / 'server-manager/private/known_hosts'
        if known_hosts.is_file():
            self.client.load_host_keys(str(known_hosts))
        self.client.set_missing_host_key_policy(paramiko.RejectPolicy())
        key = os.environ.get('NETORDER_SSH_KEY_FILE')
        kwargs = dict(hostname=config['host'], port=config['sshPort'], username=config['sshUser'],
                      timeout=20, allow_agent=False, look_for_keys=False)
        kwargs.update(key_filename=key) if key else kwargs.update(password=ssh_password())
        self.client.connect(**kwargs)
        self.client.get_transport().set_keepalive(20)
        self.sftp = self.client.open_sftp()

    def close(self):
        self.sftp.close()
        self.client.close()

    def worker(self, request, *, readonly=False, timeout=900):
        if readonly and request.get('operation') not in {'plan','package-state'}:
            raise ValueError('Read-only worker calls cannot deploy')
        # Inventory/preflight uses stdin code and creates no remote files.
        source = (HERE/'netorder_14_remote.py').read_bytes()
        envelope = base64.b64encode(json.dumps(request).encode()).decode()
        code = base64.b64encode(source).decode()
        command = "trap '' HUP; exec python3 -c \"import base64; exec(compile(base64.b64decode('" + code + "'),'<netorder14>','exec'))\" " + envelope
        _, stdout, stderr = self.client.exec_command(command, timeout=timeout)
        channel, output, error = stdout.channel, bytearray(), bytearray()
        deadline = time.monotonic() + timeout
        while not channel.exit_status_ready() or channel.recv_ready() or channel.recv_stderr_ready():
            if channel.recv_ready():
                output.extend(channel.recv(65536))
            if channel.recv_stderr_ready():
                chunk = channel.recv_stderr(65536)
                error.extend(chunk)
                print(chunk.decode('utf-8', 'replace'), end='', file=sys.stderr, flush=True)
            if time.monotonic() > deadline:
                # Do not close the channel and strand a switch halfway through. The worker
                # bounds its own readiness/rollback waits; retain its result if it is running.
                raise TimeoutError('Server 14 operation exceeded the client deadline; inspect its project lock/report before retrying')
            time.sleep(.1)
        status = channel.recv_exit_status()
        try:
            result = json.loads(output.decode('utf-8'))
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError('Server 14 worker returned no valid result; check the project report') from exc
        if status and result.get('status') not in {'blocked', 'failed', 'failed-rolled-back', 'failed-rollback-failed'}:
            raise RuntimeError('Server 14 worker failed without a structured failure result')
        return result

    def upload(self, local, remote):
        previous = time.monotonic()
        def progress(done, total):
            nonlocal previous
            if time.monotonic() - previous >= 10:
                print(f'upload {local.name}: {done}/{total} bytes', file=sys.stderr, flush=True)
                previous = time.monotonic()
        self.sftp.put(str(local), remote, callback=progress, confirm=True)


def sha_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def validate_package(folder, target):
    folder = Path(folder)
    jars = list(folder.glob('dcsd-springboot-*.jar'))
    if len(jars) != 1:
        raise RuntimeError('Official drop must contain exactly one application JAR')
    jar = jars[0]
    prefix = 'dcsd-springboot-' + target['profile'] + '-'
    if target['profile'] == 'chongqing':
        if not re.fullmatch(r'dcsd-springboot-chongqing_[0-9]{12}\.jar', jar.name):
            raise RuntimeError('Unexpected official Chongqing package name')
    elif not jar.name.startswith(prefix) or not re.fullmatch(r'[A-Za-z0-9_.-]+\.jar', jar.name):
        raise RuntimeError('Application JAR name does not match the resolved regional profile')
    for required in ['license.txt', 'sjt_agent.jar']:
        if not (folder/required).is_file() or not (folder/required).stat().st_size:
            raise RuntimeError('Official drop is missing ' + required)
    if (folder/'delivery-manifest.json').exists():
        data = json.loads((folder/'delivery-manifest.json').read_text('utf-8'))
        if data.get('deliveryType') == 'encrypted-base-ui-increment':
            raise RuntimeError('Unencrypted/incremental reassembly is not an official deployable package')
    with zipfile.ZipFile(jar) as archive:
        if 'BOOT-INF/classes/application.properties' not in archive.namelist():
            raise RuntimeError('Application is not the expected full Spring Boot artifact')
        if target['profile'] == 'chongqing':
            settings = archive.read('BOOT-INF/classes/application.properties')
            if ('BOOT-INF/classes/application-chongqing.properties' not in archive.namelist()
                    or not re.search(rb'(?m)^\s*spring\.profiles\.active\s*[:=]\s*chongqing\s*$', settings)):
                raise RuntimeError('Chongqing application profile is missing or inactive')
    names = [jar.name, 'license.txt', 'sjt_agent.jar']
    if (folder/'ReadMe.txt').is_file():
        names.append('ReadMe.txt')
    return dict(jar=jar.name, packageSha256=sha_file(jar),
                files=[dict(name=n, size=(folder/n).stat().st_size, sha256=sha_file(folder/n)) for n in names])


def download_artifact(client, build, artifact_name, destination):
    if build.get('status') != 'completed' or build.get('result') != 'succeeded':
        raise RuntimeError('Only a completed successful build can be deployed')
    artifacts = client.get_artifacts(int(build['id']))
    matches = [a for a in artifacts if a.get('name') == artifact_name]
    if len(matches) != 1:
        raise RuntimeError('Successful build has no unique expected published artifact')
    url = matches[0]['resource']['downloadUrl']
    if urlsplit(url).netloc != urlsplit(client.base_url).netloc:
        raise RuntimeError('Artifact download host differs from the configured TFS host')
    directory = Path(destination)/str(build['id'])
    directory.mkdir(parents=True, exist_ok=True)
    archive_path, partial = directory/'artifact.zip', directory/'artifact.zip.part'
    if not archive_path.exists():
        count, previous = 0, time.monotonic()
        with urlopen(Request(url, headers=client.headers), timeout=90) as response, partial.open('wb') as output:
            while chunk := response.read(4*1024*1024):
                output.write(chunk)
                count += len(chunk)
                if time.monotonic() - previous >= 10:
                    print(f'download build {build["id"]}: {count} bytes', file=sys.stderr, flush=True)
                    previous = time.monotonic()
        partial.replace(archive_path)
    with zipfile.ZipFile(archive_path) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise RuntimeError('Artifact archive contains duplicate paths')
        for info in archive.infolist():
            name = PurePosixPath(info.filename)
            original = info.orig_filename
            if name.is_absolute() or '..' in name.parts or '\\' in original or ':' in original or '\x00' in original:
                raise RuntimeError('Artifact archive contains an unsafe path')
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError('Artifact archive contains a symlink')
        archive.extractall(directory)
    folder = directory/artifact_name
    if not folder.is_dir():
        raise RuntimeError('Artifact archive does not contain the expected drop directory')
    return folder


def deploy_completed(client, project, pipeline, build, *, cache_dir, force=False, config_path=DEFAULT_CONFIG,
                     server_factory=Server):
    config = read_config(config_path)
    target, reason = target_for(project, pipeline, config)
    if target is None:
        return dict(status='not-applicable', eligible=False, reason=reason, applicationUrl=None)
    if urlsplit(client.base_url).hostname != 'dev.tellhowsoft.com' or urlsplit(client.base_url).path.rstrip('/') != '/DefaultCollection':
        raise RuntimeError('Server 14 deployment is bound to the registered TFS collection')
    if (build.get('status') != 'completed' or build.get('result') != 'succeeded'
            or int(build.get('definition', {}).get('id', 0)) != target['definitionId']
            or build.get('sourceBranch') != pipeline.get('sourceBranch')):
        raise RuntimeError('Build result, definition, or branch does not match the deployable delivery')
    server = server_factory(config)
    request = dict(operation='plan', target=target, root=config['root'])
    try:
        plan = server.worker(request, readonly=True)
        if not plan.get('eligible') or plan.get('status') == 'blocked':
            return dict(plan, buildId=build['id'])
        folder = download_artifact(client, build, pipeline.get('artifactName') or 'drop', cache_dir)
        package = validate_package(folder, target)
        package.update(buildId=int(build['id']), buildNumber=build.get('buildNumber'),
                       sourceBranch=build.get('sourceBranch'), sourceVersion=build.get('sourceVersion'),
                       definitionId=target['definitionId'], verifiedAt=datetime.now(timezone.utc).isoformat())
        check = server.worker(dict(request, operation='package-state', package=package), readonly=True)
        staging = None
        if not check.get('releaseMatches'):
            allocation = server.worker(dict(request, operation='allocate-staging', package=package))
            if not allocation.get('stagingDirectory'):
                raise RuntimeError('Could not allocate a checked regional staging directory: ' + str(allocation.get('reason', allocation.get('status'))))
            staging = allocation['stagingDirectory']
            for item in package['files']:
                server.upload(folder/item['name'], staging+'/'+item['name'])
        result = server.worker(dict(request, operation='deploy', package=package, staging=staging,
                                    forceRedeploy=force), timeout=900)
        result.update(buildId=int(build['id']), buildNumber=build.get('buildNumber'),
                      packageSha256=package['packageSha256'])
        return result
    finally:
        server.close()


def deployment_exit_code(result):
    if not result.get('eligible'):
        return 0
    return 0 if result.get('status') in {'deployed', 'already-current'} else 5


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', action='store_true', help='Read-only per-project eligibility/address inventory')
    parser.add_argument('--store-credential', action='store_true', help='Store NETORDER_SSH_PASSWORD in Windows Credential Manager')
    args = parser.parse_args()
    if args.store_credential:
        store_credential()
        print(json.dumps({'credentialStored': read_config()['credentialTarget']}))
        return 0
    if not args.inventory:
        parser.error('Use --inventory, or run run_tfs_pipeline.py with --deploy-14')
    config, results = read_config(), []
    server = Server(config)
    try:
        for target in config['projects']:
            if target.get('deferredByUser'):
                results.append(dict(standardName=target['standardName'],directory=target['directory'],
                    status='deferred-by-user',eligible=False,applicationUrl=None,reason='temporarily-deferred-by-user-20261030'))
                continue
            results.append(server.worker(dict(operation='plan', root=config['root'], target=target), readonly=True))
    finally:
        server.close()
    print(json.dumps(dict(host=config['host'], root=config['root'], projects=results), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, RuntimeError, OSError, TimeoutError) as error:
        print('ERROR: ' + str(error), file=sys.stderr)
        raise SystemExit(1)
