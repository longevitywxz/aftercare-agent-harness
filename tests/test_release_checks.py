import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert
from backend.config import Settings
from backend.db import Database, users
from backend.main import create_app
from backend.knowledge.checks import CHECKS, allowed_action
from backend.contracts import CreateTicket
from backend.tickets.service import TicketService
from backend.knowledge import paper_memory


@pytest.fixture
def app(tmp_path):
    settings = Settings(database_url='sqlite:///' + str(tmp_path/'release.sqlite'), workflow_variant='two')
    return create_app(settings)


def test_check_updates_version_and_snapshot_and_does_not_trust_wrong_owner(app):
    service = app.state.tickets
    detail = service.create(1, CreateTicket(title='纸张尺寸异常', description='显示纸张尺寸不匹配。',
        deviceFamily='printer', deviceModel='HL-L2460DW', connectionType='wifi', requestId='checks'))
    from backend.knowledge.checks import save
    from backend.contracts import CheckUpdate, Problem
    tid = detail['ticket']['id']
    result = save(service, tid, 1, CheckUpdate(requestId='c1', expectedVersion=1, checks={'tray_size':'confirmed'}))
    assert result['ticket']['version'] == 2
    cached = save(service, tid, 1, CheckUpdate(requestId='c1', expectedVersion=1, checks={'tray_size':'confirmed'}))
    assert cached == result
    assert result['ticket']['diagnosticChecks'] == {'tray_size':'confirmed'}
    assert result['analysis']['ticketVersion'] == 2
    with pytest.raises(Problem):
        save(service, tid, 2, CheckUpdate(requestId='c2', expectedVersion=2, checks={'job_size':'confirmed'}))
    with pytest.raises(Problem):
        save(service, tid, 1, CheckUpdate(requestId='c3', expectedVersion=1, checks={'job_size':'confirmed'}))
    reopened = save(service, tid, 1, CheckUpdate(requestId='c4', expectedVersion=2, checks={'tray_size':'pending'}))
    assert reopened['ticket']['diagnosticChecks']['tray_size'] == 'pending'


def test_unknown_actions_are_not_assumed_complete():
    assert allowed_action('检查电源', {'tray_size':'confirmed'})
    assert allowed_action(CHECKS['tray_size'], {'tray_size':'pending'})
    assert not allowed_action(CHECKS['tray_size'], {'tray_size':'confirmed'})


def test_real_memory_options_and_validate_reject_confirmed_action(tmp_path):
    import json
    from evaluation.compare_devices import HarnessRun
    from evaluation.paper_memory import seed, FIXTURE
    runner = HarnessRun(tmp_path, Settings(workflow_variant='two', paper_memory_mode='wiki'))
    try:
        seed(runner, json.loads(FIXTURE.read_bytes()))
        ticket = {'id':1, 'ownerId':1, 'deviceFamily':'printer', 'deviceModel':'HL-L2460DW',
                  'connectionType':'wifi', 'description':'显示纸张尺寸不匹配。',
                  'diagnosticChecks':{key:'confirmed' for key in CHECKS}}
        with runner.db.engine.connect() as conn:
            assert paper_memory.options(conn, ticket, 'wiki') == {}
            assert paper_memory.options(conn, {**ticket, 'ownerId':2}, 'wiki') == {}
            open_ticket = {**ticket, 'diagnosticChecks':{}}
            opts = paper_memory.options(conn, open_ticket, 'wiki')
            row = next(iter(opts.values()))
            check = {'action':row['action'], 'sourceIds':[r['id'] for r in row['evidence']]}
            assert paper_memory.validate(conn, open_ticket, [check])
            assert not paper_memory.validate(conn, ticket, [check])
    finally:
        runner.close()


def test_trace_omits_raw_output_and_enforces_owner(app):
    client = TestClient(app)
    token = client.post('/api/auth/login', json={'username':'user','password':'demo-password'}).json()['token']
    headers = {'Authorization':'Bearer '+token}
    response = client.post('/api/tickets', headers=headers, json={
        'title':'应用异常', 'description':'拍照后闪退', 'requestId':'trace'})
    tid = response.json()['ticket']['id']
    data = client.get(f'/api/tickets/{tid}/trace', headers=headers).json()
    assert data['ticketId'] == tid
    assert 'rawOutputs' not in data
    assert client.get(f'/api/tickets/{tid}/trace').status_code == 401
