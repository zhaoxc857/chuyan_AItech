"""内存 SQLite 走实际入队、扮演和下一题读取，只替换模型生成。"""
import uuid

import pytest

from career_sim.domain.models import TrainingSession
from career_sim.providers.answer_focus import answer_probe
from career_sim.providers.base import ActorReply, ProviderInvalidOutput
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.openai_compatible import OpenAIActorProvider
from career_sim.providers.resolver import ProviderResolver
from test_byok_api import headers
from test_engagement_journey import _practice


def _run(factory, contracts, monkeypatch, answers, respond, *, mode="normal"):
    calls = []

    def generate(request):
        calls.append(request)
        return ActorReply(respond(request), request.probe_candidates[0], "offline")

    if mode == "mock":
        monkeypatch.setattr(MockActorProvider, "generate", lambda self, request: generate(request))
    else:
        actor = OpenAIActorProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="mock")
        monkeypatch.setattr(actor, "generate", generate)
        monkeypatch.setattr(
            ProviderResolver, "resolve_actor",
            lambda self, session, *, pack, **kw: (actor.actor_source, actor, pack.actor_config),
        )

    with _practice(factory, contracts, monkeypatch, "c02") as (client, url, clock, worker, detail):
        if mode == "controlled":
            with factory() as session:
                session.get(TrainingSession, uuid.UUID(detail["sessionId"])).controlled_mode = True
                session.commit()
        for index, answer in enumerate(answers, 1):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": answer},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            view = client.get(url)
            assert "unadapted_probe" not in view.text
            detail = view.json()
            assert len(calls) == index
            latest = detail["recentTurns"][-1]
            assert latest["studentAnswer"]["text"] == answer
            assert detail["nextQuestion"]["text"] == latest["roleReply"]["text"]
            assert detail["nextQuestion"]["probeKey"] == calls[-1].probe_candidates[0]
        return calls[-1], latest


@pytest.mark.parametrize(("answer", "prefix", "expected"), [
    ("您希望看到哪些指标？", "", "业务趋势"),
    ("有数据样本吗？", "好的，", "数据"),
    ("下个月几号交付？", " 收 到！ ", "具体哪天"),
])
def test_generic_echo_becomes_focused_script(sqlite_session_factory, contracts, monkeypatch, answer, prefix, expected):
    request, turn = _run(
        sqlite_session_factory, contracts, monkeypatch, [answer],
        lambda r: prefix + (r.probe_text.replace("？", " ? ") if prefix else r.probe_text),
    )
    assert turn["roleMode"] == turn["actorSource"] == "script_fallback"
    assert turn["actorIssue"] == "invalid_output" and not turn.get("actorModelId")
    assert turn["roleReply"]["source"] == "role_script_fallback"
    assert turn["roleReply"]["text"] == answer_probe(request)
    assert expected in turn["roleReply"]["text"]


@pytest.mark.parametrize(("mode", "answer", "respond"), [
    ("normal", "您希望看到哪些指标？", lambda r: "我最关心业务趋势。" + r.probe_text),
    ("normal", "您希望看到哪些指标？", lambda r: answer_probe(r)),
    ("normal", "我想一想。", lambda r: "好的。" + r.probe_text),
    ("controlled", "您希望看到哪些指标？", lambda r: r.probe_text),
    ("mock", "您希望看到哪些指标？", lambda r: r.probe_text),
])
def test_keep_model_response(sqlite_session_factory, contracts, monkeypatch, mode, answer, respond):
    request, turn = _run(sqlite_session_factory, contracts, monkeypatch, [answer], respond, mode=mode)
    assert turn["actorSource"] == ("mock" if mode == "mock" else "openai-compatible")
    assert turn["roleMode"] == "model" and not turn.get("actorIssue")
    assert turn["roleReply"]["text"] == respond(request)


@pytest.mark.parametrize(("answer", "fail"), [
    ("先用样例对账。", False),
    ("先用样例对账。", True),
    ("我想一想。", True),
])
def test_disclosure_and_probe_survive_fallback(sqlite_session_factory, contracts, monkeypatch, answer, fail):
    def respond(r):
        if not r.prewritten_text:
            return answer_probe(r)
        if fail:
            raise ProviderInvalidOutput()
        return "好的。" + r.prewritten_text + r.probe_text

    request, turn = _run(
        sqlite_session_factory, contracts, monkeypatch, ["您希望看到哪些指标？", "按角色分开看。", answer], respond,
    )
    assert request.probe_candidates == ("probe.req.acceptance",)
    assert turn["roleMode"] == turn["actorSource"] == "script_fallback"
    assert turn["actorIssue"] == "invalid_output"
    assert turn["roleReply"]["text"] == request.prewritten_text + (answer_probe(request) or request.probe_text)
    assert turn["roleReply"]["text"].count("销售部") == 1
