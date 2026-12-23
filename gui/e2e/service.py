"""Exercise the packaged web build against a checkout using an isolated test home."""
import os
import sys
import tempfile
import types
from pathlib import Path
from contextlib import ExitStack

# Never carry model credentials or a proxy into the fixture.
for key in list(os.environ):
    if key.upper().endswith(('_KEY','_SECRET','_TOKEN','_PROXY','_API')): os.environ.pop(key)
assert len(sys.argv) == 3
root=Path(sys.argv[1]).resolve()
sys.path.insert(0,str(root))
# Some developer machines have an unrelated installed `tests` package. Keep the
# checkout's fixtures ahead of it without changing the product import path.
tests=types.ModuleType('tests')
tests.__path__=[str(root/'tests')]
sys.modules['tests']=tests
with ExitStack() as context:
    area=Path(context.enter_context(tempfile.TemporaryDirectory(prefix='mis-gui-')))
    os.environ['MISAKA_HOME']=str(area/'home')
    os.environ['HOME']=str(area)
    if os.name=='nt':os.environ['USERPROFILE']=str(area)
    if sys.argv[2]=='controls':os.environ['MISAKA_OFFLINE']='1'
    os.chdir(root)
    fixture = None
    if sys.argv[2] in {'research','controls'}:
        import pytest
        from contextlib import contextmanager
        from tests.serve.test_research_api import model
        context.enter_context(contextmanager(model.__wrapped__)(context.enter_context(pytest.MonkeyPatch.context()),area))
    if sys.argv[2]=='skills':
        from misaka.config import home
        from misaka.core.skills import layers
        from misaka.serve.app import ServeConfig, create_app
        from starlette.testclient import TestClient

        profile = home.path('roles_root') / 'last_order'
        skills = profile / 'skills'
        bodies = {
            'demo': '---\nname: demo\ndescription: Synthetic text-only acceptance skill\n---\nKeep quotations exact.',
            'second': '---\nname: second\ndescription: Second synthetic acceptance skill\n---\nReturn the evidence limits.',
        }
        for name, body in bodies.items():
            target = skills / name / 'SKILL.md'
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body.encode('utf-8'))
        other = home.path('roles_root') / 'other-role' / 'skills' / 'private-role' / 'SKILL.md'
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(b'---\nname: private-role\ndescription: Must stay outside the selected role\n---\nNot visible.')
        config = layers.load_skills_config()
        config['skill_write_mode'] = 'allow'
        layers.write_skills_config(config)

        app = create_app(ServeConfig(port=8798, root=home.path('desktop')))
        with TestClient(app, base_url=app.state.origin, headers={'Origin': app.state.origin}) as client:
            token = client.post('/api/pair', json={'code': app.state.auth.issue_code(desktop=True)}).json()['token']
            client.headers['Authorization'] = 'Bearer ' + token
            workspace = client.post('/api/v1/workspaces', json={'name': 'Skills 验收'}).json()
            client.post('/api/v1/setup/preferences', json={
                'scope': 'project', 'workspaceId': workspace['id'], 'revision': 0,
                'values': {'localOnly': True},
            })
        fixture = {
            'workspaceId': workspace['id'],
            'workspaceName': workspace['name'],
            'home': str(area / 'home'),
            'profile': str(profile),
            'skills': str(skills),
            'bodies': bodies,
        }
    if sys.argv[2].startswith('lcm'):
        os.environ['MISAKA_OFFLINE']='1'
        from lcm_fixture import seed_lcm
        fixture=seed_lcm()
    from subprocess import Popen, PIPE
    command=[sys.executable,"-m","misaka","serve","--desktop","--ui-dir",str(Path(__file__).resolve().parents[1]/'apps/web/dist')]
    if sys.argv[2]=='lcm-unknown':
        command=[sys.executable,str(Path(__file__).with_name('lcm_unknown_service.py')),str(Path(__file__).resolve().parents[1]/'apps/web/dist'),str(root)]
    with Popen(command, stdin=PIPE, stdout=PIPE, text=True) as proc:
        import json
        hello=json.loads(proc.stdout.readline())
        ready={k:hello[k] for k in ('origin','pairCode')}
        if sys.argv[2]=='skills':
            ready.update(fixture)
        if fixture is not None and sys.argv[2].startswith('lcm'):
            ready['fixture']=fixture
            ready['managerToken']=hello['managerToken']
        print(json.dumps(ready),flush=True)
        sys.stdin.readline()
        proc.stdin.close()
        proc.wait(25)
