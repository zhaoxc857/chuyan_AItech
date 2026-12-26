"""仅用回环套接字和即时生成的测试证书核对最终 HTTP 请求及 C01 评审上下文。"""

import http.client
import json
import os
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from career_sim.providers import chatgpt_network
from career_sim.providers import openai_compatible as transport
from career_sim.providers.base import ConfirmedAnswer
from career_sim.textutil import segment_text
from career_sim.usecases.release_content import build_judge_request, hidden_reference_texts

TOKEN = "offline-synthetic-only"
QUESTIONS = (
    "本次延期预计会影响哪些验收和上线安排？哪些信息还需要核实？",
    "项目资源有限时，您会先向我确认哪些硬截止、试用范围或验收条件？",
    "哪些时间已经得到双方确认？其他要求要在什么时候向谁核实清楚？",
    "如果周五必须试用核心流程，您能否给出两种方案并说明如何选择？",
    "请按执行顺序说明每项工作由谁负责，何时交付，怎样确认完成？",
    "我应该查看哪些证据才能确认联调已完成，请说明具体核验方式。",
    "如果验收时遇到阻碍，您将在何时向谁升级，还能如何减少影响？",
    "下一次您会在何时更新进度，发送哪些资料，由谁确认后续安排？",
)


def _c01_request(pack, provider, model, limit):
    text = ("请核对验收清单，" * 30 + "我会每天同步新进度。") * 6
    spans = tuple((s.segment_id, s.text) for s in segment_text(text))
    assert len(text) == 1500 and len(spans) == 6
    snapshot = "00000000-0000-4000-8000-000000000000"
    return build_judge_request(
        pack, snapshot_id=snapshot, request_key=f"assessment.judge_score:snapshot:{snapshot}:primary:g1",
        answers=[ConfirmedAnswer(f"answer-{i:02}", i, text, spans, question=q)
                 for i, q in enumerate(QUESTIONS, 1)],
        approved_reference_facts=hidden_reference_texts(pack),
        judge_config={**pack.judge_config, "modelId": model, "provider": provider, "maxOutputTokens": limit},
    )


def _local_tls(tmp_path, host, sni):
    # 信任仅限本次测试的临时证书。不改系统证书，不关闭主机名或证书验证。
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.set_servername_callback(lambda sock, name, ctx: sni.append(name))
    pem = tmp_path / "one-use.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    try:
        server.load_cert_chain(pem)
    finally:
        pem.unlink()
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.load_verify_locations(cadata=cert.public_bytes(serialization.Encoding.PEM).decode())
    assert client.check_hostname and client.verify_mode == ssl.CERT_REQUIRED
    return server, client


def _reply(stream):
    review = json.dumps({"criteria": [{"code": "D1.1", "status": "not_observed",
                                      "notObservedReason": "no_valid_evidence"}]})
    if not stream:
        message = {"role": "assistant", "content": review}
        return json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode()
    event = {"type": "response.completed", "response": {
        "status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": review},
        ]}],
    }}
    return (': 心跳\r\n\r\ndata: {"type":"response.output_text.delta","delta":"部分"}\r\n\r\n'
            f'event: response.completed\r\ndata: {json.dumps(event)}\r\n\r\ndata: [DONE]\r\n\r\n').encode()


def _serve_one(listener, tls, host, tunnel):
    stream = host == "api.openai.com"
    raw, _ = listener.accept()
    with raw:
        raw.settimeout(5)
        if tunnel:
            with raw.makefile("rb") as reader:
                assert reader.readline().split()[:2] == [b"CONNECT", f"{host}:443".encode()]
                plain = http.client.parse_headers(reader)
                assert set(plain.keys()) <= {"Host"} and TOKEN not in str(plain)
            raw.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        with tls.wrap_socket(raw, server_side=True) as secure, secure.makefile("rb") as reader:
            path = "/v1/responses" if stream else "/chat/completions"
            assert reader.readline() == f"POST {path} HTTP/1.1\r\n".encode()
            headers = http.client.parse_headers(reader)
            assert headers.get_all("Host") == [host]
            assert headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
            body = reader.read(int(headers["Content-Length"]))
            assert TOKEN.encode() not in body
            mime = b"text/event-stream" if stream else b"application/json"
            secure.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: " + mime +
                           b"\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
            data = _reply(stream)
            # 第一块仅含第一个汉字的首字节，其余边界与 SSE 事件也不对齐。
            for block in (data[:3], data[3:29], data[29:]):
                secure.sendall(b"%x\r\n" % len(block) + block + b"\r\n")
            secure.sendall(b"0\r\n\r\n")
            assert reader.read(1) == b""  # 客户端已释放连接，隧道内没有第二次提交。
            return json.loads(body)


@pytest.mark.parametrize("host,model,limit", [
    ("api.openai.com", "plan-test", 2048),
    ("api.deepseek.com", "deepseek-v4-pro", 4096),
    ("compatible.example", "compatible-test", 2048),
])
def test_c01_review_on_wire(monkeypatch, tmp_path, pack, host, model, limit):
    plan = host == "api.openai.com"
    provider = "chatgpt-plan" if plan else "openai-compatible"
    judge = (transport.ChatGPTJudgeProvider(model_id=model, token=TOKEN, timeout_ms=5000) if plan else
             transport.OpenAIJudgeProvider(base_url=f"https://{host}", model_id=model, api_key=TOKEN, timeout_ms=5000))
    request = _c01_request(pack, provider, model, limit)
    dns, peers, sni, messages = [], [], [], []
    server, client = _local_tls(tmp_path, host, sni)
    monkeypatch.setattr(ssl, "create_default_context", lambda: client)
    direct = ("8.8.8.8", 443)  # 仅记录传输层的选址，连接始终指向本机监听端口。

    def resolve(name, port, **kwargs):
        dns.append((name, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", direct)]

    def connect(peer, timeout, *args):
        peers.append(peer)
        sock = socket.socket()
        sock.settimeout(timeout)
        sock.connect(local)
        return sock

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(max_workers=1) as pool:
        local = listener.getsockname()
        listener.settimeout(5)
        for index in range(2):
            tunnel = plan and index == 0
            proxy = f"http://127.0.0.1:{local[1]}" if tunnel else ""
            monkeypatch.setattr(chatgpt_network, "_windows_proxy", lambda _, value=proxy: value)
            future = pool.submit(_serve_one, listener, server, host, tunnel)
            current = replace(request, snapshot_id=str(index) + request.snapshot_id[1:])
            with patch.object(transport, "_read_http_body", wraps=transport._read_http_body) as read:
                result = judge.review(current)
            assert result.snapshot_id == current.snapshot_id and result.criteria[0].code == "D1.1"
            assert read.call_count == 1 and read.call_args.args[-1] == (8 * 1024 * 1024 if plan else 512 * 1024)
            body = future.result(timeout=6)
            assert body["model"] == model
            if plan:
                assert set(body) == {"model", "input", "stream", "store"}
                assert body["stream"] is True and body["store"] is False
                messages.append(body["input"][1]["content"])
            else:
                assert body["max_tokens"] == limit and body["temperature"] == 0.2 and body["stream"] is False
                messages.append(body["messages"][1]["content"])
            context = json.loads(messages[-1])
            assert context["requestKey"] == request.request_key and context["snapshotId"] == current.snapshot_id
            assert context["rubric"] == request.rubric and len(context["confirmedAnswers"]) == 8
            assert [sum(len(seg["text"]) for seg in row["segments"]) for row in context["confirmedAnswers"]] == [1500] * 8
    assert sni == [host, host] and peers == [local if plan else direct, direct]
    assert dns == [(host, 443)] * (1 if plan else 2)
    _measure_prefix(messages)


def _measure_prefix(messages):
    # 只计算用户 JSON，排除系统消息、外层传输和转义。复原旧字段顺序做配对比较。
    fixed_keys = ("scenarioStableKey", "scenarioTitle", "scenarioGoal", "publicConstraints",
                  "issuedCriteria", "rubric", "approvedReferenceFacts", "maxQuoteCodePoints")
    legacy_keys = ("snapshotId", *fixed_keys, "requestKey", "confirmedAnswers")
    before = []
    for message in messages:
        data = json.loads(message)
        assert tuple(data) == (*fixed_keys, "confirmedAnswers", "snapshotId", "requestKey")
        before.append(json.dumps({key: data[key] for key in legacy_keys}, ensure_ascii=False))
    old, new = len(os.path.commonprefix(before)), len(os.path.commonprefix(messages))
    fixed = messages[0].index('"confirmedAnswers"')
    print(f"C01 8 x 1500 | user JSON {len(before[0])} -> {len(messages[0])} | fixed {fixed} | prefix {old} -> {new}")
    assert old == 16 and len(before[0]) == len(messages[0])
    assert new > fixed > messages[0].index('"maxQuoteCodePoints"') > messages[0].index('"rubric"')
