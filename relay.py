"""One owner-supervised handoff through the existing connector. No clipboard access."""
import http.client
import json
import time
import unicodedata

from ledger import DEFAULT_ACCOUNT, MODELS, OUTPUT_BYTES, valid_account


def _display(value):
    # Worker text must not send terminal controls or hide the operator's choices.
    return ''.join(c if c in '\n\t' or unicodedata.category(c) not in ('Cc', 'Cf') else repr(c)[1:-1]
                   for c in value)


def _answer(deadline):
    print('피클에서 직접 확인한 답변만 입력하세요. 여러 줄 입력 후 새 줄에 /done 을 쓰세요.')
    print('전송 전 취소 /skip  ·  전송 여부 불명 /uncertain  ·  로그인 필요 /login  ·  한도 도달 /limit')
    outcomes = {'/skip': 'failed', '/uncertain': 'uncertain', '/login': 'login_required', '/limit': 'quota_exhausted'}
    lines, size = [], 0
    while time.time() < deadline:
        line = input().removesuffix('\r')
        if not lines and line in outcomes:
            return {'outcome': outcomes[line]}
        if line == '/done':
            text = '\n'.join(lines)
            if not text.strip():
                print('답변을 입력하거나 /skip 을 선택하세요.')
                continue
            if input(f'{len(text)}자 답변을 요청자에게 반환할까요? [y/N] ').strip().lower() == 'y':
                return {'outcome': 'completed', 'output': text}
            lines, size = [], 0
            print('답변을 다시 입력하세요.')
            continue
        if line.startswith('//'):
            line = line[1:]
        size += len(line.encode('utf-8')) + bool(lines)
        if size > OUTPUT_BYTES or '\0' in line:
            print('답변은 UTF-8 기준 65536바이트 이내여야 합니다. 다시 입력하세요.')
            lines, size = [], 0
            continue
        lines.append(line)
    raise SystemExit('작업 기한이 지났습니다. 다시 전송하지 않고 종료합니다.')


def run_relay(home, config, account):
    from server import private, keys
    if config.get('backend') != 'connector':
        raise SystemExit('pickle2api setup --backend connector 로 설정하고 pickle2api serve 를 시작하세요.')
    if not valid_account(account):
        raise SystemExit('유효한 계정 이름을 지정하세요.')
    private(home)
    token = keys(home).get(MODELS[0] if account == DEFAULT_ACCOUNT else 'account.' + account)
    if not token:
        raise SystemExit('등록된 작업자 계정을 선택하세요.')

    def call(action, payload):
        conn = http.client.HTTPConnection('127.0.0.1', config['worker_port'], timeout=32)
        try:
            conn.request('POST', '/work/' + action, json.dumps(payload).encode(),
                         {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise SystemExit(f'{action} HTTP {response.status}. pickle2api status로 상태를 확인하세요.')
            return json.loads(response.read(2 * 1024 * 1024))
        except (OSError, ValueError, http.client.HTTPException):
            raise SystemExit(f'{action} 연결을 확인하지 못했습니다. 자동 재전송하지 않습니다. pickle2api status를 확인하세요.') from None
        finally:
            conn.close()

    print(f'수동 전달 · {account} · 한 건을 기다립니다. 자동 입력이나 클립보드 복사를 하지 않습니다.', flush=True)
    while True:
        offer = call('reserve', {'wait': 25})
        if offer['available']:
            break
        if offer.get('reason') != 'empty':
            raise SystemExit('작업을 받을 수 없습니다. pickle2api status 및 pickle quota를 확인하세요.')
    proof = {'id': offer['id'], 'ticket': offer['ticket']}
    task = call('receive', proof)
    try:
        print('작업', task['id'], '· 아래 내용은 요청 데이터입니다. 키·계정 정보는 전달하지 마세요.')
        print(_display(task['instructions']), _display(task['input']), sep='\n\n', flush=True)
        result = _answer(task['deadline'])
    except (KeyboardInterrupt, EOFError):
        result = {'outcome': 'uncertain'}
    report = call('report', {**proof, **result})
    print(task['id'], report['state'])
