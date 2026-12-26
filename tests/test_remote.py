"""Testes automatizados do Controle Remoto Mobile (`/ws/remote`, Fase 1 MVP)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from hub import config as cfgmod
from hub import network as netmod
from hub.server import create_app


@pytest.fixture()
def remote_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cfgmod, "data_dir", lambda: data_dir)
    monkeypatch.setattr(cfgmod, "cache_dir", lambda: cache_dir)
    monkeypatch.setattr(netmod, "lan_ips", lambda: ["192.168.1.10"])
    app = create_app()
    return app, data_dir


def test_csp_allows_ws_and_wss(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        resp = client.get("/")
        assert resp.status_code == 200
        csp = resp.headers["content-security-policy"]
        assert "connect-src 'self' ws: wss:" in csp
        assert "media-src 'self' blob: mediastream:" in csp


def test_producer_handshake_restrictions(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        client.post("/api/config", json={"lan_enabled": True})
        cookie_val = app.state.pairing.session_value()

        # Role inválido -> rejeitado
        with pytest.raises(WebSocketDisconnect) as exc_role:
            with client.websocket_connect("/ws/remote?role=invalid"):
                pass
        assert exc_role.value.code == 1008

        # Producer em loopback com Origin chrome-extension:// -> aceito
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as ws:
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"
            assert isinstance(pong["ts"], int)

        # Producer em loopback com Origin externa -> rejeitado
        with pytest.raises(WebSocketDisconnect) as exc_orig:
            with client.websocket_connect(
                "/ws/remote?role=producer",
                headers={"origin": "https://evil.example.com"},
            ):
                pass
        assert exc_orig.value.code == 1008

        # Producer via proxy (X-Forwarded-For) -> rejeitado
        with pytest.raises(WebSocketDisconnect) as exc_proxy:
            with client.websocket_connect(
                "/ws/remote?role=producer",
                headers={"x-forwarded-for": "192.168.1.55"},
            ):
                pass
        assert exc_proxy.value.code == 1008

        # Producer fora de loopback (LAN) -> rejeitado mesmo com lan_enabled e cookie válido
        lan_client = TestClient(app, client=("192.168.1.55", 50000))
        lan_client.cookies.set(netmod.COOKIE, cookie_val)
        with pytest.raises(WebSocketDisconnect) as exc_lan:
            with lan_client.websocket_connect(
                "/ws/remote?role=producer",
                headers={"origin": "chrome-extension://abcdef"},
            ):
                pass
        assert exc_lan.value.code == 1008


def test_controller_handshake_lan_pairing(remote_env) -> None:
    app, data_dir = remote_env
    with TestClient(app) as client:
        # Loopback sem cookie -> aceito (testes locais)
        with client.websocket_connect("/ws/remote?role=controller") as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "welcome"
            assert isinstance(welcome["controllerId"], str) and len(welcome["controllerId"]) >= 8
            assert welcome["producerConnected"] is False
            assert welcome["streaming"] is False
            first = ws.receive_json()
            assert first["type"] == "notice"
            assert first["code"] == "producer_offline"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"

        # Com produtor conectado (mesmo antes de state_sync), welcome informa producerConnected=True
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ):
            with client.websocket_connect("/ws/remote?role=controller") as ws_online:
                w_online = ws_online.receive_json()
                assert w_online["type"] == "welcome"
                assert w_online["producerConnected"] is True
                assert w_online["streaming"] is False

        # LAN com lan_enabled=False -> rejeitado
        lan_client = TestClient(app, client=("192.168.1.55", 51000))
        with pytest.raises(WebSocketDisconnect) as exc_off:
            with lan_client.websocket_connect("/ws/remote?role=controller"):
                pass
        assert exc_off.value.code == 1008

        # Habilita LAN e obtém cookie de pareamento real via /pair (lan_pairing.json)
        client.post("/api/config", json={"lan_enabled": True})
        assert (data_dir / "lan_pairing.json").is_file() is False or app.state.pairing.load()["pin"]
        pin = app.state.pairing.load()["pin"]
        assert (data_dir / "lan_pairing.json").is_file()

        # LAN sem cookie -> rejeitado
        with pytest.raises(WebSocketDisconnect) as exc_nocookie:
            with lan_client.websocket_connect("/ws/remote?role=controller"):
                pass
        assert exc_nocookie.value.code == 1008

        # LAN com cookie inválido -> rejeitado
        lan_bad = TestClient(app, client=("192.168.1.56", 51001))
        lan_bad.cookies.set(netmod.COOKIE, "invalido")
        with pytest.raises(WebSocketDisconnect) as exc_bad:
            with lan_bad.websocket_connect("/ws/remote?role=controller"):
                pass
        assert exc_bad.value.code == 1008

        # Pareamento real via /pair -> cookie válido -> aceito
        pair_resp = lan_client.post(
            "/pair",
            content=f"pin={pin}",
            follow_redirects=False,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert pair_resp.status_code == 303
        with lan_client.websocket_connect("/ws/remote?role=controller") as ws:
            welcome = ws.receive_json()
            assert welcome["type"] == "welcome"
            msg = ws.receive_json()
            assert msg["type"] == "notice"
            assert msg["code"] == "producer_offline"
            ws.send_json({"type": "ping"})
            assert ws.receive_json()["type"] == "pong"


def test_broker_state_cache_broadcast_command_notice_and_disconnect(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        sample_state = {
            "type": "state_sync",
            "playing": True,
            "currentTime": 42.5,
            "duration": 1420.0,
            "playbackRate": 1.25,
            "volume": 0.8,
            "muted": False,
            "title": "Episódio 1",
            "episodeUrl": "https://example.com/ep1",
            "hasSkipButton": True,
            "lastCommandSeq": 3,
            "timestamp": 1700000000000,
        }

        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl1:
                assert ctl1.receive_json()["type"] == "welcome"
                prod.send_json(sample_state)
                got1 = ctl1.receive_json()
                assert got1 == {**sample_state, "hasNextEpisode": False}

                # Segundo controlador entra depois e recebe imediatamente o cache do último state_sync
                with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                    assert ctl2.receive_json()["type"] == "welcome"
                    cached = ctl2.receive_json()
                    assert cached == {**sample_state, "hasNextEpisode": False}

                    # Comando válido com seq chega ao produtor
                    ctl1.send_json({"type": "command", "seq": 4, "action": "seek", "value": 120.0})
                    cmd = prod.receive_json()
                    assert cmd["controllerId"]
                    assert {k: v for k, v in cmd.items() if k != "controllerId"} == {"type": "command", "seq": 4, "action": "seek", "value": 120.0}

                    # Ação inválida volta como erro só para quem enviou
                    ctl1.send_json({"type": "command", "seq": 5, "action": "rm_rf", "value": None})
                    assert ctl1.receive_json() == {"type": "notice", "code": "invalid_command", "message": "", "seq": 5}

                    # Notice é repassado a todos os controladores
                    prod.send_json({"type": "notice", "code": "autoplay_blocked", "message": "Click to play"})
                    n1 = ctl1.receive_json()
                    n2 = ctl2.receive_json()
                    assert n1 == {"type": "notice", "code": "autoplay_blocked", "message": "Click to play"}
                    assert n2 == {"type": "notice", "code": "autoplay_blocked", "message": "Click to play"}

                    # Novo state_sync vai para ambos os controladores
                    updated = {**sample_state, "currentTime": 120.0, "lastCommandSeq": 4}
                    prod.send_json(updated)
                    assert ctl1.receive_json()["lastCommandSeq"] == 4
                    assert ctl2.receive_json()["lastCommandSeq"] == 4

                # Ao sair do contexto do produtor, ctl1 recebe producer_disconnected
            # Dentro do bloco ctl1? Testar desconexão em conexão separada abaixo

        # Desconexão limpa do produtor notifica controlador conectado
        with client.websocket_connect("/ws/remote?role=controller") as ctl_watch:
            assert ctl_watch.receive_json()["type"] == "welcome"
            first = ctl_watch.receive_json()
            assert first["code"] == "producer_offline"
            with client.websocket_connect(
                "/ws/remote?role=producer",
                headers={"origin": "chrome-extension://abcdef"},
            ) as prod2:
                prod2.send_json(sample_state)
                assert ctl_watch.receive_json()["type"] == "state_sync"
            disc = ctl_watch.receive_json()
            assert disc == {"type": "notice", "code": "producer_disconnected", "message": ""}
            assert app.state.remote_broker.stats() == {"producer": False, "controllers": 1, "has_state": False}

    # Após encerrar lifespan, broker está totalmente limpo
    assert app.state.remote_broker.stats() == {"producer": False, "controllers": 0, "has_state": False}


def _receive_within(ws: WebSocketTestSession, seconds: float = 5.0) -> dict:
    """`receive_json` com prazo: falha em vez de travar a suíte."""
    async def _get() -> dict:
        with anyio.fail_after(seconds):
            return await ws._send_rx.receive()
    return json.loads(ws.portal.call(_get)["text"])


def test_disconnect_notifications_survive_handler_cancellation(remote_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regressão do travamento intermitente (job do CI parado por 6 h).

    Ao sair do contexto, o TestClient manda `disconnect` e cancela o handler em seguida. Se o
    cancelamento vence, o `finally` do endpoint não pode perder `rtc_leave`/`producer_disconnected`.
    Sem o `disconnect`, o cancelamento sempre vence e o caso fica determinístico.
    """
    app, _ = remote_env
    origin = {"origin": "chrome-extension://abcdef"}
    with TestClient(app) as client:
        with client.websocket_connect("/ws/remote?role=producer", headers=origin) as prod:
            with monkeypatch.context() as m:
                m.setattr(WebSocketTestSession, "close", lambda *_a, **_k: None)
                with client.websocket_connect("/ws/remote?role=controller") as ctl:
                    cid = ctl.receive_json()["controllerId"]
            assert _receive_within(prod) == {"type": "rtc_leave", "controllerId": cid}

        with client.websocket_connect("/ws/remote?role=controller") as watch:
            assert watch.receive_json()["type"] == "welcome"
            assert watch.receive_json()["code"] == "producer_offline"
            with monkeypatch.context() as m:
                m.setattr(WebSocketTestSession, "close", lambda *_a, **_k: None)
                with client.websocket_connect("/ws/remote?role=producer", headers=origin):
                    pass
            assert _receive_within(watch)["code"] == "producer_disconnected"
            assert app.state.remote_broker.stats() == {"producer": False, "controllers": 1, "has_state": False}


def test_broker_close_idempotent(remote_env) -> None:
    app, _ = remote_env
    asyncio.run(app.state.remote_broker.close())
    assert app.state.remote_broker.stats() == {"producer": False, "controllers": 0, "has_state": False}


def test_cues_sync_full_patch_episode_switch_and_replay(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        state_msg = {
            "type": "state_sync",
            "playing": True,
            "currentTime": 12.0,
            "duration": 600.0,
            "playbackRate": 1.0,
            "volume": 1.0,
            "muted": False,
            "title": "EP 1",
            "episodeUrl": "https://example.com/ep1",
            "hasSkipButton": False,
            "lastCommandSeq": 1,
            "timestamp": 1700000001000,
        }
        sub_state_msg = {
            "type": "subtitle_state",
            "episodeId": "ep-1",
            "active": True,
            "studentMode": True,
            "swapEmphasis": False,
            "srcLang": "ja",
            "targetLang": "pt-BR",
            "offset": 0.25,
        }
        full_msg = {
            "type": "cues_sync",
            "episodeId": "ep-1",
            "mode": "full",
            "version": 1,
            "cues": [
                {"id": 2, "start": 10.0, "end": 12.5, "orig": "二行目", "tr": ""},
                {"id": 1, "start": 2.0, "end": 4.5, "orig": "一行目", "tr": "Primeira"},
            ],
        }
        patch_msg = {
            "type": "cues_sync",
            "episodeId": "ep-1",
            "mode": "patch",
            "version": 2,
            "cues": [
                {"id": 2, "start": 10.0, "end": 12.5, "orig": "二行目", "tr": "Segunda"},
                {"id": 3, "start": 6.0, "end": 8.0, "orig": "挿入", "tr": "Inserida"},
            ],
        }

        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl1:
                assert ctl1.receive_json()["type"] == "welcome"
                prod.send_json(state_msg)
                assert ctl1.receive_json()["type"] == "state_sync"

                prod.send_json(sub_state_msg)
                assert ctl1.receive_json() == sub_state_msg

                prod.send_json(full_msg)
                got_full = ctl1.receive_json()
                assert got_full["mode"] == "full"
                # Ordenado por (start, id)
                assert [c["id"] for c in got_full["cues"]] == [1, 2]

                prod.send_json(patch_msg)
                got_patch = ctl1.receive_json()
                assert got_patch["mode"] == "patch"
                assert got_patch["version"] == 2
                assert [c["id"] for c in got_patch["cues"]] == [3, 2]

                # Patch de outro episódio deve ser ignorado
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "ep-other",
                    "mode": "patch",
                    "version": 99,
                    "cues": [{"id": 99, "start": 1.0, "end": 2.0, "orig": "X", "tr": "Y"}],
                })

                # Controller tentando enviar cues_sync ou subtitle_state é bloqueado
                ctl1.send_json({
                    "type": "cues_sync",
                    "episodeId": "ep-1",
                    "mode": "full",
                    "version": 500,
                    "cues": [{"id": 777, "start": 0.0, "end": 1.0, "orig": "hack", "tr": "hack"}],
                })
                ctl1.send_json({
                    "type": "subtitle_state",
                    "episodeId": "ep-1",
                    "active": False,
                    "studentMode": False,
                    "swapEmphasis": True,
                    "srcLang": "xx",
                    "targetLang": "yy",
                    "offset": 9.0,
                })
                ctl1.send_json({"type": "ping"})
                assert ctl1.receive_json()["type"] == "pong"

                # Novo controlador recebe replay imediato em sequência: state_sync -> subtitle_state -> cues_sync(full mesclado)
                with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                    assert ctl2.receive_json()["type"] == "welcome"
                    r1 = ctl2.receive_json()
                    r2 = ctl2.receive_json()
                    r3 = ctl2.receive_json()
                    assert r1["type"] == "state_sync"
                    assert r2 == sub_state_msg
                    assert r3["type"] == "cues_sync"
                    assert r3["mode"] == "full"
                    assert r3["episodeId"] == "ep-1"
                    assert r3["version"] == 2
                    assert [c["id"] for c in r3["cues"]] == [1, 3, 2]
                    assert r3["cues"][2]["tr"] == "Segunda"

                # Troca de episodeId em modo full limpa subtitle_state do episódio anterior
                ep2_full = {
                    "type": "cues_sync",
                    "episodeId": "ep-2",
                    "mode": "full",
                    "version": 1,
                    "cues": [{"id": 10, "start": 1.0, "end": 3.0, "orig": "新", "tr": "Novo"}],
                }
                prod.send_json(ep2_full)
                assert ctl1.receive_json()["episodeId"] == "ep-2"
                assert app.state.remote_broker.subtitle_stats() == {
                    "episode_id": "ep-2",
                    "version": 1,
                    "cues": 1,
                    "has_subtitle_state": False,
                }

                # Novo controlador após troca recebe state_sync e cues_sync do ep-2 (sem subtitle_state antigo)
                with client.websocket_connect("/ws/remote?role=controller") as ctl3:
                    assert ctl3.receive_json()["type"] == "welcome"
                    assert ctl3.receive_json()["type"] == "state_sync"
                    replay_ep2 = ctl3.receive_json()
                    assert replay_ep2["type"] == "cues_sync"
                    assert replay_ep2["episodeId"] == "ep-2"
                    assert len(replay_ep2["cues"]) == 1

        # Ao desconectar o produtor, cache de legendas é limpo
        assert app.state.remote_broker.subtitle_stats() == {
            "episode_id": "",
            "version": 0,
            "cues": 0,
            "has_subtitle_state": False,
        }


def test_cues_limits_truncation_and_oversized_payload(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                assert ctl.receive_json()["type"] == "welcome"
                # 5100 cues -> truncado para 5000 e texto longo truncado para 1000 chars
                many_cues = [
                    {
                        "id": i,
                        "start": float(i),
                        "end": float(i) + 0.5,
                        "orig": "a" * 1200 if i == 0 else "x",
                        "tr": "b" * 1200 if i == 0 else "y",
                    }
                    for i in range(5100)
                ]
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "ep-big",
                    "mode": "full",
                    "version": 1,
                    "cues": many_cues,
                })
                got = ctl.receive_json()
                assert got["type"] == "cues_sync"
                assert len(got["cues"]) == 5000
                assert len(got["cues"][0]["orig"]) == 1000
                assert len(got["cues"][0]["tr"]) == 1000
                assert app.state.remote_broker.subtitle_stats()["cues"] == 5000

                # Payload > 2 MB deve ser rejeitado graciosamente sem derrubar o WebSocket
                huge_raw = '{"type":"notice","code":"huge","message":"' + ("z" * (2 * 1024 * 1024 + 100)) + '"}'
                prod.send_text(huge_raw)
                prod.send_json({"type": "ping"})
                assert prod.receive_json()["type"] == "pong"
                assert app.state.remote_broker.subtitle_stats()["cues"] == 5000


def test_remote_status_endpoint_auth_and_state(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        # Loopback inicial sem produtor
        st0 = client.get("/api/remote/status")
        assert st0.status_code == 200
        assert st0.json() == {
            "producer_connected": False,
            "controllers": 0,
            "title": "",
            "playing": False,
            "cues_count": 0,
            "streaming": False,
        }

        # Habilita LAN e valida proteção 401 do lan_guard
        client.post("/api/config", json={"lan_enabled": True})
        pin = app.state.pairing.load()["pin"]
        lan_client = TestClient(app, client=("192.168.1.77", 52000))
        denied = lan_client.get("/api/remote/status")
        assert denied.status_code == 401

        pair_resp = lan_client.post(
            "/pair",
            content=f"pin={pin}",
            follow_redirects=False,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert pair_resp.status_code == 303
        assert lan_client.get("/api/remote/status").status_code == 200

        # Produtor conectado com state_sync + cues_sync + 1 controlador
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                assert ctl.receive_json()["type"] == "welcome"
                prod.send_json({
                    "type": "state_sync",
                    "playing": True,
                    "currentTime": 42.0,
                    "duration": 1400.0,
                    "playbackRate": 1.0,
                    "volume": 1.0,
                    "muted": False,
                    "title": "Frieren EP 03",
                    "episodeUrl": "https://example.com/ep3",
                    "hasSkipButton": False,
                    "lastCommandSeq": 0,
                    "timestamp": 1700000002000,
                })
                assert ctl.receive_json()["type"] == "state_sync"
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "ep-3",
                    "mode": "full",
                    "version": 1,
                    "cues": [
                        {"id": 1, "start": 10.0, "end": 12.0, "orig": "行くぞ", "tr": "Vamos lá"},
                        {"id": 2, "start": 15.0, "end": 18.0, "orig": "待って", "tr": "Espera"},
                    ],
                })
                assert ctl.receive_json()["type"] == "cues_sync"

                st_live = lan_client.get("/api/remote/status")
                assert st_live.status_code == 200
                assert st_live.json() == {
                    "producer_connected": True,
                    "controllers": 1,
                    "title": "Frieren EP 03",
                    "playing": True,
                    "cues_count": 2,
                    "streaming": False,
                }

        # Após desconexão do produtor, status volta ao estado ocioso
        assert client.get("/api/remote/status").json() == {
            "producer_connected": False,
            "controllers": 0,
            "title": "",
            "playing": False,
            "cues_count": 0,
            "streaming": False,
        }


def test_remote_study_flow_explain_and_vocab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    cache_dir = tmp_path / "cache"
    data_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cfgmod, "data_dir", lambda: data_dir)
    monkeypatch.setattr(cfgmod, "cache_dir", lambda: cache_dir)

    explain_payload = {
        "traducao": "esperar",
        "pronunciation": "matte",
        "literal": "forma te de matsu",
        "funcional": "Usado para pedir que alguém aguarde um instante.",
        "exemplo": "ちょっと待って。",
        "exemplo_traducao": "Espere um pouco.",
    }

    def fake_gemini(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "candidates": [{
                "content": {
                    "parts": [{"text": json.dumps(explain_payload, ensure_ascii=False)}],
                },
            }],
        })

    app = create_app(llm_transport=httpx.MockTransport(fake_gemini))
    with TestClient(app) as client:
        client.post("/api/config", json={
            "llm": {"provider": "gemini", "api_key": "fake-key-123"},
        })

        exp = client.post("/api/explain", json={
            "word": "待って",
            "sentence": "ちょっと待って！",
            "translation": "Espera um pouco!",
            "source": "ja",
            "target": "pt-BR",
        })
        assert exp.status_code == 200
        data = exp.json()
        assert data["traducao"] == "esperar"
        assert data["pronunciation"] == "matte"
        assert data["nota"]

        saved = client.post("/api/vocab", json={
            "termo": "待って",
            "frase": "ちょっと待って！",
            "traducao": data["traducao"],
            "traducao_frase": "Espera um pouco!",
            "nota": data["nota"],
            "literal": data["literal"],
            "pronunciacao": data["pronunciation"],
            "exemplo": data["exemplo"],
            "exemplo_traducao": data["exemplo_traducao"],
            "idioma_origem": "ja",
            "idioma_destino": "pt-BR",
            "fonte": "Controle Remoto",
            "titulo": "Frieren EP 03",
            "tempo": "00:42",
        })
        assert saved.status_code == 200
        assert saved.json()["ok"] is True

        listed = client.get("/api/vocab")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["termo"] == "待って"
        assert items[0]["titulo"] == "Frieren EP 03"
        assert items[0]["fonte"] == "Controle Remoto"
        assert items[0]["tempo"] == "00:42"
        assert "srs" in items[0]


def test_webrtc_signaling_isolation_spoofing_limits_and_cleanup(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl_a:
                wel_a = ctl_a.receive_json()
                assert wel_a["type"] == "welcome"
                assert wel_a["streaming"] is False
                id_a = wel_a["controllerId"]

                with client.websocket_connect("/ws/remote?role=controller") as ctl_b:
                    wel_b = ctl_b.receive_json()
                    assert wel_b["type"] == "welcome"
                    id_b = wel_b["controllerId"]
                    assert id_a != id_b

                    # Broadcast de rtc_state atualiza /api/remote/status
                    rtc_on = {
                        "type": "rtc_state",
                        "streaming": True,
                        "width": 1280,
                        "height": 720,
                        "fps": 30,
                        "pcAudioMuted": False,
                        "reason": "",
                    }
                    prod.send_json(rtc_on)
                    assert ctl_a.receive_json() == rtc_on
                    assert ctl_b.receive_json() == rtc_on
                    assert client.get("/api/remote/status").json()["streaming"] is True

                    # Novo controlador recebe welcome já com streaming=True e streamMeta
                    with client.websocket_connect("/ws/remote?role=controller") as ctl_c:
                        wel_c = ctl_c.receive_json()
                        assert wel_c["type"] == "welcome"
                        assert wel_c["streaming"] is True
                        assert wel_c["streamMeta"]["width"] == 1280
                        assert wel_c["streamMeta"]["height"] == 720
                        assert wel_c["streamMeta"]["fps"] == 30
                    # Ao sair ctl_c, produtor recebe rtc_leave automático
                    leave_c = prod.receive_json()
                    assert leave_c == {"type": "rtc_leave", "controllerId": wel_c["controllerId"]}

                    # Spoofing de controllerId em rtc_join é sobrescrito pelo ID real do socket
                    ctl_a.send_json({"type": "rtc_join", "controllerId": "spoofed-id"})
                    got_join = prod.receive_json()
                    assert got_join == {"type": "rtc_join", "controllerId": id_a}

                    # rtc_offer endereçado apenas ao ctl_a (ctl_b não recebe)
                    prod.send_json({"type": "rtc_offer", "controllerId": id_a, "sdp": "v=0 offer-a"})
                    offer_a = ctl_a.receive_json()
                    assert offer_a == {"type": "rtc_offer", "controllerId": id_a, "sdp": "v=0 offer-a"}

                    # rtc_answer vindo de ctl_a com id falsificado é sobrescrito para id_a
                    ctl_a.send_json({"type": "rtc_answer", "controllerId": id_b, "sdp": "v=0 answer-a"})
                    assert prod.receive_json() == {"type": "rtc_answer", "controllerId": id_a, "sdp": "v=0 answer-a"}

                    # rtc_ice bidirecional (incluindo candidate: None)
                    ice_cand = {"candidate": "candidate:1 1 UDP 1 127.0.0.1 9 typ host", "sdpMid": "0"}
                    ctl_a.send_json({"type": "rtc_ice", "controllerId": "fake", "candidate": ice_cand})
                    assert prod.receive_json() == {"type": "rtc_ice", "controllerId": id_a, "candidate": ice_cand}
                    prod.send_json({"type": "rtc_ice", "controllerId": id_a, "candidate": None})
                    assert ctl_a.receive_json() == {"type": "rtc_ice", "controllerId": id_a, "candidate": None}

                    # Garante que ctl_b recebeu zero mensagens destinadas a ctl_a
                    prod.send_json({"type": "rtc_offer", "controllerId": id_b, "sdp": "v=0 offer-b"})
                    assert ctl_b.receive_json() == {"type": "rtc_offer", "controllerId": id_b, "sdp": "v=0 offer-b"}

                    # rtc_control válido encaminhado; inválido ignorado
                    ctl_a.send_json({"type": "rtc_control", "action": "set_quality", "value": "4k"})
                    ctl_a.send_json({"type": "rtc_control", "action": "set_quality", "value": "1080p"})
                    assert prod.receive_json() == {
                        "type": "rtc_control",
                        "action": "set_quality",
                        "value": "1080p",
                        "controllerId": id_a,
                    }
                    ctl_a.send_json({"type": "rtc_control", "action": "set_quality", "value": "480p"})
                    assert prod.receive_json() == {
                        "type": "rtc_control",
                        "action": "set_quality",
                        "value": "480p",
                        "controllerId": id_a,
                    }
                    ctl_a.send_json({"type": "rtc_control", "action": "set_pc_audio", "value": True})
                    assert prod.receive_json() == {
                        "type": "rtc_control",
                        "action": "set_pc_audio",
                        "value": True,
                        "controllerId": id_a,
                    }

                    # SDP > 64 KB é descartado sem derrubar o WebSocket
                    ctl_a.send_json({"type": "rtc_answer", "sdp": "x" * (64 * 1024 + 50)})
                    ctl_a.send_json({"type": "ping"})
                    assert ctl_a.receive_json()["type"] == "pong"

                # Após desconexão abrupta de ctl_b, produtor recebe rtc_leave automático
                assert prod.receive_json() == {"type": "rtc_leave", "controllerId": id_b}

                # Quando produtor cai, streaming volta a False e controller recebe rtc_state(False) + notice
        with client.websocket_connect("/ws/remote?role=controller") as ctl_watch:
            assert ctl_watch.receive_json()["type"] == "welcome"
            assert ctl_watch.receive_json()["code"] == "producer_offline"
            with client.websocket_connect(
                "/ws/remote?role=producer",
                headers={"origin": "chrome-extension://abcdef"},
            ) as prod2:
                prod2.send_json({
                    "type": "rtc_state",
                    "streaming": True,
                    "width": 1280,
                    "height": 720,
                    "fps": 30,
                    "pcAudioMuted": False,
                    "reason": "",
                })
                assert ctl_watch.receive_json()["streaming"] is True
                assert client.get("/api/remote/status").json()["streaming"] is True
            reset_rtc = ctl_watch.receive_json()
            assert reset_rtc["type"] == "rtc_state"
            assert reset_rtc["streaming"] is False
            disc = ctl_watch.receive_json()
            assert disc["type"] == "notice"
            assert disc["code"] == "producer_disconnected"
            assert client.get("/api/remote/status").json()["streaming"] is False


def test_next_episode_has_next_and_subtitle_progress_contract(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl1:
                assert ctl1.receive_json()["type"] == "welcome"

                # Retrocompatibilidade: state_sync sem hasNextEpisode -> False
                base_state = {
                    "type": "state_sync",
                    "playing": True,
                    "currentTime": 10.0,
                    "duration": 1400.0,
                    "playbackRate": 1.0,
                    "volume": 1.0,
                    "muted": False,
                    "title": "EP 1",
                    "episodeUrl": "https://example.com/ep1",
                    "hasSkipButton": False,
                    "lastCommandSeq": 0,
                    "timestamp": 1700000010000,
                }
                prod.send_json(base_state)
                assert ctl1.receive_json()["hasNextEpisode"] is False

                # hasNextEpisode: True
                prod.send_json({**base_state, "hasNextEpisode": True})
                assert ctl1.receive_json()["hasNextEpisode"] is True

                # command next_episode encaminhado ao produtor
                ctl1.send_json({"type": "command", "seq": 9, "action": "next_episode", "value": None})
                cmd_ne = prod.receive_json()
                assert cmd_ne["controllerId"]
                assert {k: v for k, v in cmd_ne.items() if k != "controllerId"} == {
                    "type": "command",
                    "seq": 9,
                    "action": "next_episode",
                    "value": None,
                }

                # notice next_episode_unavailable encaminhado aos controladores
                prod.send_json({"type": "notice", "code": "next_episode_unavailable", "message": ""})
                assert ctl1.receive_json() == {
                    "type": "notice",
                    "code": "next_episode_unavailable",
                    "message": "",
                }

                # subtitle_state com status inválido é descartado, sem quebrar retrocompatibilidade
                prod.send_json({
                    "type": "subtitle_state",
                    "episodeId": "ep-1",
                    "active": False,
                    "studentMode": True,
                    "swapEmphasis": False,
                    "srcLang": "ja",
                    "targetLang": "pt-BR",
                    "offset": 0.0,
                    "status": "invalid_status",
                })
                old_sub = ctl1.receive_json()
                assert "status" not in old_sub

                # subtitle_state completo com status, translatedCount e totalCount
                rich_sub = {
                    "type": "subtitle_state",
                    "episodeId": "ep-1",
                    "active": True,
                    "studentMode": True,
                    "swapEmphasis": False,
                    "srcLang": "ja",
                    "targetLang": "pt-BR",
                    "offset": 0.2,
                    "status": "translating",
                    "translatedCount": 12,
                    "totalCount": 40,
                }
                prod.send_json(rich_sub)
                assert ctl1.receive_json() == rich_sub

                # Replay para novo controlador preserva hasNextEpisode e progresso de tradução
                with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                    assert ctl2.receive_json()["type"] == "welcome"
                    replay_state = ctl2.receive_json()
                    replay_sub = ctl2.receive_json()
                    assert replay_state["hasNextEpisode"] is True
                    assert replay_sub == rich_sub


def test_cr_rpc_isolation_spoofing_limits_and_open_episode(remote_env) -> None:
    from hub import imghosts

    csp_img = imghosts.csp_img_src()
    assert "https://imgsrv.crunchyroll.com" in csp_img
    assert "https://www.crunchyroll.com" in csp_img

    app, _ = remote_env
    with TestClient(app) as client:
        # 1. Sem produtor conectado -> cr_request devolve producer_offline para o solicitante
        with client.websocket_connect("/ws/remote?role=controller") as ctl_off:
            w = ctl_off.receive_json()
            cid_off = w["controllerId"]
            assert ctl_off.receive_json() == {
                "type": "notice",
                "code": "producer_offline",
                "message": "",
            }
            ctl_off.send_json({
                "type": "cr_request",
                "reqId": "r-off",
                "op": "continue_watching",
                "params": {},
            })
            assert ctl_off.receive_json() == {
                "type": "cr_response",
                "controllerId": cid_off,
                "reqId": "r-off",
                "ok": False,
                "data": {},
                "error": "producer_offline",
            }

        # 2. Com produtor + 2 controladores: isolamento, anti-spoofing, op inválido, payload_too_large e open_episode
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl1:
                cid1 = ctl1.receive_json()["controllerId"]
                with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                    cid2 = ctl2.receive_json()["controllerId"]
                    assert cid1 != cid2

                    # op inválido volta como erro
                    ctl1.send_json({"type": "cr_request", "reqId": "r-bad", "op": "evil_op", "params": {}})
                    assert ctl1.receive_json()["error"] == "invalid_request"
                    # anti-spoofing: ctl1 manda controllerId falso, broker sobrescreve com cid1
                    ctl1.send_json({
                        "type": "cr_request",
                        "controllerId": cid2,
                        "reqId": "r-1",
                        "op": "search",
                        "params": {"q": "firefly"},
                    })
                    fwd = prod.receive_json()
                    assert fwd == {
                        "type": "cr_request",
                        "controllerId": cid1,
                        "reqId": "r-1",
                        "op": "search",
                        "params": {"q": "firefly"},
                    }

                    # cr_response é entregue SOMENTE para ctl1 (ctl2 recebe pong antes de qualquer vazamento)
                    prod.send_json({
                        "type": "cr_response",
                        "controllerId": cid1,
                        "reqId": "r-1",
                        "ok": True,
                        "data": {"items": [{"id": "GT123"}]},
                        "error": "",
                    })
                    assert ctl1.receive_json()["data"] == {"items": [{"id": "GT123"}]}
                    ctl2.send_json({"type": "ping"})
                    assert ctl2.receive_json()["type"] == "pong"

                    # payload > 256 KB é truncado em erro payload_too_large
                    prod.send_json({
                        "type": "cr_response",
                        "controllerId": cid1,
                        "reqId": "r-big",
                        "ok": True,
                        "data": {"blob": "x" * (270 * 1024)},
                        "error": "",
                    })
                    assert ctl1.receive_json() == {
                        "type": "cr_response",
                        "controllerId": cid1,
                        "reqId": "r-big",
                        "ok": False,
                        "data": {},
                        "error": "payload_too_large",
                    }

                    # open_episode rejeita URLs maliciosas e aceita /watch/ oficial da Crunchyroll
                    for bad_url in (
                        "javascript:alert(1)",
                        "http://www.crunchyroll.com/watch/GE00384155JAJP/slug",
                        "https://evil.com/watch/GE00384155JAJP/slug",
                        "https://www.crunchyroll.com/series/GT00383999/firefly",
                        "https://www.crunchyroll.com/watch/GE00384155JAJP?x=1",
                    ):
                        ctl1.send_json({"type": "command", "seq": 10, "action": "open_episode", "value": {"url": bad_url}})

                    ctl1.send_json({
                        "type": "command",
                        "seq": 11,
                        "action": "open_episode",
                        "value": {"url": "https://www.crunchyroll.com/watch/GE00384155JAJP/an-unwanted-repayment"},
                    })
                    ctl1.send_json({
                        "type": "command",
                        "seq": 12,
                        "action": "open_episode",
                        "value": {"url": "https://www.crunchyroll.com/pt-br/watch/GE00384156JAJP"},
                    })
                    op1 = prod.receive_json()
                    op2 = prod.receive_json()
                    assert op1["controllerId"] and op2["controllerId"]
                    assert {k: v for k, v in op1.items() if k != "controllerId"} == {
                        "type": "command",
                        "seq": 11,
                        "action": "open_episode",
                        "value": {"url": "https://www.crunchyroll.com/watch/GE00384155JAJP/an-unwanted-repayment"},
                    }
                    assert {k: v for k, v in op2.items() if k != "controllerId"} == {
                        "type": "command",
                        "seq": 12,
                        "action": "open_episode",
                        "value": {"url": "https://www.crunchyroll.com/pt-br/watch/GE00384156JAJP"},
                    }


def test_cr_browse_and_categories_schema_bounds(remote_env) -> None:
    from hub import remote_routes

    assert "browse" in remote_routes.ALLOWED_CR_OPS
    assert "categories" in remote_routes.ALLOWED_CR_OPS

    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                cid = ctl.receive_json()["controllerId"]

                # categories limpa params extras
                ctl.send_json({
                    "type": "cr_request",
                    "reqId": "c-1",
                    "op": "categories",
                    "params": {"extra": "ignored", "sort": "popular"},
                })
                assert prod.receive_json() == {
                    "type": "cr_request",
                    "controllerId": cid,
                    "reqId": "c-1",
                    "op": "categories",
                    "params": {},
                }

                # browse com defaults
                ctl.send_json({
                    "type": "cr_request",
                    "reqId": "b-def",
                    "op": "browse",
                    "params": {},
                })
                assert prod.receive_json() == {
                    "type": "cr_request",
                    "controllerId": cid,
                    "reqId": "b-def",
                    "op": "browse",
                    "params": {"sort": "popular", "start": 0, "n": 24},
                }

                # browse válido completo
                ctl.send_json({
                    "type": "cr_request",
                    "reqId": "b-ok",
                    "op": "browse",
                    "params": {
                        "sort": "simulcast",
                        "category": "slice of life",
                        "start": 24,
                        "n": 12,
                    },
                })
                assert prod.receive_json() == {
                    "type": "cr_request",
                    "controllerId": cid,
                    "reqId": "b-ok",
                    "op": "browse",
                    "params": {
                        "sort": "simulcast",
                        "category": "slice of life",
                        "start": 24,
                        "n": 12,
                    },
                }

                # Payloads inválidos são descartados pelo broker
                bad_params = [
                    {"sort": "popularity"},
                    {"sort": "evil"},
                    {"sort": 123},
                    {"sort": "popular", "extra": 1},
                    {"sort": "popular", "start": -1},
                    {"sort": "popular", "start": 2001},
                    {"sort": "popular", "start": True},
                    {"sort": "popular", "n": 0},
                    {"sort": "popular", "n": 25},
                    {"sort": "popular", "n": False},
                    {"sort": "popular", "category": "../bad"},
                    {"sort": "popular", "category": "Action"},
                    {"sort": "popular", "category": "a&b=c"},
                    {"sort": "popular", "category": "x" * 33},
                ]
                for i, params in enumerate(bad_params):
                    ctl.send_json({
                        "type": "cr_request",
                        "reqId": f"b-bad-{i}",
                        "op": "browse",
                        "params": params,
                    })
                    assert remote_routes._normalize_cr_request(
                        {"type": "cr_request", "reqId": f"b-bad-{i}", "op": "browse", "params": params},
                        cid,
                    ) is None

                # Confirma que nenhum dos inválidos chegou ao producer
                ctl.send_json({
                    "type": "cr_request",
                    "reqId": "b-sentinel",
                    "op": "browse",
                    "params": {"sort": "new", "start": 0, "n": 10},
                })
                assert prod.receive_json() == {
                    "type": "cr_request",
                    "controllerId": cid,
                    "reqId": "b-sentinel",
                    "op": "browse",
                    "params": {"sort": "new", "start": 0, "n": 10},
                }


def test_ext_state_replay_sanitization_and_ext_commands(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws/remote?role=producer",
            headers={"origin": "chrome-extension://abcdef"},
        ) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl1:
                assert ctl1.receive_json()["type"] == "welcome"

                # ext_state com campos secretos extras e chave vazando no erro -> sanitizado
                prod.send_json({
                    "type": "ext_state",
                    "provider": "gemini",
                    "llmKeys": {"gemini": "AIzaSyLEAKED1234567890"},
                    "providers": [
                        {
                            "id": "gemini",
                            "label": "Gemini",
                            "configured": True,
                            "model": "gemini-3.5-flash-lite",
                            "apiKey": "AIzaSyLEAKED1234567890",
                        },
                        {
                            "id": "evil_provider",
                            "label": "Evil",
                            "configured": True,
                            "model": "x",
                        },
                    ],
                    "tracks": [
                        {
                            "id": "en-US:captions",
                            "lang": "en-US",
                            "kind": "captions",
                            "label": "en-US (captions)",
                            "active": True,
                            "extra": "drop-me",
                        }
                    ],
                    "cacheHit": True,
                    "keepalive": True,
                    "lastError": {
                        "code": "bad_key",
                        "message": "Fail with gsk_LEAKEDGROQKEY123456 and sk-LEAKEDORKEY123456",
                        "at": 1700000000,
                    },
                })
                got = ctl1.receive_json()
                assert got == {
                    "type": "ext_state",
                    "provider": "gemini",
                    "targetLang": "pt-BR",
                    "providers": [
                        {
                            "id": "gemini",
                            "label": "Gemini",
                            "configured": True,
                            "model": "gemini-3.5-flash-lite",
                        }
                    ],
                    "tracks": [
                        {
                            "id": "en-US:captions",
                            "lang": "en-US",
                            "kind": "captions",
                            "label": "en-US (captions)",
                            "active": True,
                        }
                    ],
                    "cacheHit": True,
                    "keepalive": True,
                    "lastError": {
                        "code": "bad_key",
                        "message": "Fail with [redacted] and [redacted]",
                        "at": 1700000000,
                    },
                    "srsSync": {"lastSyncAt": 0, "total": 0, "status": "idle"},
                }

                # Novo controlador recebe replay automático do ext_state
                with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                    assert ctl2.receive_json()["type"] == "welcome"
                    assert ctl2.receive_json() == got
                assert prod.receive_json()["type"] == "rtc_leave"

                # Comandos inválidos são descartados; os 4 válidos são encaminhados
                ctl1.send_json({"type": "command", "seq": 1, "action": "set_provider", "value": {"provider": "bad"}})
                ctl1.send_json({"type": "command", "seq": 2, "action": "select_track", "value": {"trackId": ""}})
                ctl1.send_json({"type": "command", "seq": 3, "action": "set_provider", "value": {"provider": "groq"}})
                ctl1.send_json({"type": "command", "seq": 4, "action": "select_track", "value": {"trackId": "en-US:captions"}})
                ctl1.send_json({"type": "command", "seq": 5, "action": "retranslate", "value": None})
                ctl1.send_json({"type": "command", "seq": 6, "action": "clear_sub_cache", "value": None})

                for exp in (
                    {"type": "command", "seq": 3, "action": "set_provider", "value": {"provider": "groq"}},
                    {"type": "command", "seq": 4, "action": "select_track", "value": {"trackId": "en-US:captions"}},
                    {"type": "command", "seq": 5, "action": "retranslate", "value": None},
                    {"type": "command", "seq": 6, "action": "clear_sub_cache", "value": None},
                ):
                    got_cmd = prod.receive_json()
                    assert got_cmd["controllerId"]
                    assert {k: v for k, v in got_cmd.items() if k != "controllerId"} == exp
                ctl1.send_json({"type": "command", "seq": 7, "action": "sync_srs", "value": None})
                got_srs = prod.receive_json()
                assert got_srs["controllerId"]
                assert {k: v for k, v in got_srs.items() if k != "controllerId"} == {"type": "command", "seq": 7, "action": "sync_srs", "value": None}


def test_srs_sync_endpoint_bidirectional_conflict_tombstone_and_cors(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        # 1. Seed no Hub via /api/vocab
        r_save = client.post("/api/vocab", json={
            "termo": "kaze",
            "frase": "Kaze ga tsuyoi",
            "traducao": "vento",
            "idioma_origem": "ja",
            "idioma_destino": "pt-BR",
        })
        assert r_save.status_code == 200
        hub_id = r_save.json()["item"]["id"]

        # 2. CORS preflight com Origin chrome-extension:// em loopback é aceito; origem externa é negada
        r_opt_ok = client.options("/api/srs/sync", headers={"origin": "chrome-extension://epfglenmgnhjcbfmjcoploinaciigblc"})
        assert r_opt_ok.status_code == 204
        assert r_opt_ok.headers["access-control-allow-origin"] == "chrome-extension://epfglenmgnhjcbfmjcoploinaciigblc"

        r_opt_bad = client.options("/api/srs/sync", headers={"origin": "https://evil.example"})
        assert r_opt_bad.status_code == 403

        # 3. Payload > 512 KB é rejeitado com 413
        big_body = '{"items":[{"word":"' + ('a' * (520 * 1024)) + '"}]}'
        r_big = client.post("/api/srs/sync", content=big_body, headers={"content-type": "application/json"})
        assert r_big.status_code == 413

        # 4. Sync bidirecional: extensão envia termo novo ("yama") e versão mais recente de "kaze"
        future_ms = 2_000_000_000_000
        r_sync = client.post(
            "/api/srs/sync",
            json={
                "items": [
                    {
                        "word": "yama",
                        "lang": "ja",
                        "supportLang": "pt-BR",
                        "translation": "montanha",
                        "updatedAt": future_ms,
                        "reps": 2,
                        "intervalDays": 6,
                    },
                    {
                        "word": "kaze",
                        "lang": "ja",
                        "supportLang": "pt-BR",
                        "translation": "vento forte",
                        "updatedAt": future_ms,
                        "reps": 3,
                        "intervalDays": 10,
                    },
                ]
            },
            headers={"origin": "chrome-extension://epfglenmgnhjcbfmjcoploinaciigblc"},
        )
        assert r_sync.status_code == 200
        body = r_sync.json()
        assert body["ok"] is True
        assert body["stats"]["added"] == 1
        assert body["stats"]["updated"] == 1
        items_by_word = {it["word"]: it for it in body["items"]}
        assert items_by_word["yama"]["translation"] == "montanha"
        assert items_by_word["kaze"]["translation"] == "vento forte"
        assert items_by_word["kaze"]["reps"] == 3

        # 5. Soft delete (tombstone) no Hub -> não aparece em /api/vocab e aparece com deletedAt > 0 no sync
        assert client.delete(f"/api/vocab/{hub_id}").status_code == 200
        assert all(it["termo"] != "kaze" for it in client.get("/api/vocab").json()["items"])

        # Reenvio antigo de "kaze" sem deletedAt NÃO ressuscita o item
        r_sync2 = client.post("/api/srs/sync", json={
            "items": [{"word": "kaze", "lang": "ja", "translation": "vento velho", "updatedAt": 1000, "deletedAt": 0}]
        })
        assert r_sync2.status_code == 200
        assert all(it["termo"] != "kaze" for it in client.get("/api/vocab").json()["items"])
        kaze_item = next(it for it in r_sync2.json()["items"] if it["word"] == "kaze")
        assert kaze_item["deletedAt"] > 0


def test_remote_controller_id_and_language_allowlists(remote_env) -> None:
    """Comandos encaminham controllerId, validam switch_audio_version/set_target_lang e episode_versions."""
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect("/ws/remote?role=producer") as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                welcome = ctl.receive_json()
                assert welcome["type"] == "welcome"
                cid = welcome["controllerId"]
                assert cid

                # 1. pause encaminha controllerId
                ctl.send_json({"type": "command", "seq": 1, "action": "pause", "value": None})
                got = prod.receive_json()
                assert got["action"] == "pause"
                assert got["controllerId"] == cid

                # 2. switch_audio_version aceita URL CR válida e rejeita URL externa
                ctl.send_json({
                    "type": "command",
                    "seq": 2,
                    "action": "switch_audio_version",
                    "value": {"url": "https://evil.example/watch/GE111PTBR", "guid": "GE111PTBR"},
                })
                assert ctl.receive_json()["seq"] == 2
                ctl.send_json({
                    "type": "command",
                    "seq": 3,
                    "action": "switch_audio_version",
                    "value": {
                        "url": "https://www.crunchyroll.com/watch/GE111PTBR/my-ep",
                        "guid": "GE111PTBR",
                        "audioLocale": "pt-BR",
                    },
                })
                sw = prod.receive_json()
                assert sw["action"] == "switch_audio_version"
                assert sw["value"]["guid"] == "GE111PTBR"
                assert sw["controllerId"] == cid

                # 3. set_target_lang aceita allowlist e descarta idioma inválido
                ctl.send_json({"type": "command", "seq": 4, "action": "set_target_lang", "value": {"targetLang": "xx-ZZ"}})
                assert ctl.receive_json()["seq"] == 4
                ctl.send_json({"type": "command", "seq": 5, "action": "set_target_lang", "value": {"targetLang": "ja"}})
                tl = prod.receive_json()
                assert tl["action"] == "set_target_lang"
                assert tl["value"] == {"targetLang": "ja"}

                # 4. cr_request episode_versions sanitiza params
                ctl.send_json({"type": "cr_request", "reqId": "r1", "op": "episode_versions", "params": {"episodeId": "bad!"}})
                assert ctl.receive_json()["error"] == "invalid_request"
                ctl.send_json({"type": "cr_request", "reqId": "r2", "op": "episode_versions", "params": {"episodeId": "GE111JAJP", "locale": "pt-BR"}})
                cr = prod.receive_json()
                assert cr["type"] == "cr_request"
                assert cr["op"] == "episode_versions"
                assert cr["reqId"] == "r2"
                assert cr["params"] == {"episodeId": "GE111JAJP", "locale": "pt-BR"}

                # 5. ext_state propaga targetLang em allowlist
                prod.send_json({"type": "ext_state", "provider": "offline", "targetLang": "en", "providers": [], "tracks": []})
                ext_st = ctl.receive_json()
                assert ext_st["type"] == "ext_state"
                assert ext_st["targetLang"] == "en"
                assert ctl.receive_json()["type"] == "producer_capabilities"

                # 6. cues_sync full vazio sem forceClear no mesmo episódio NÃO limpa snapshot
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "GE111JAJP",
                    "mode": "full",
                    "version": 1,
                    "cues": [{"id": 1, "start": 1.0, "end": 3.0, "orig": "hi", "tr": "oi"}],
                })
                c1 = ctl.receive_json()
                assert c1["type"] == "cues_sync" and len(c1["cues"]) == 1
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "GE111JAJP",
                    "mode": "full",
                    "version": 2,
                    "cues": [],
                })
                prod.send_json({
                    "type": "cues_sync",
                    "episodeId": "GE111JAJP",
                    "mode": "full",
                    "version": 3,
                    "cues": [],
                    "forceClear": True,
                })
                c2 = ctl.receive_json()
                assert c2["version"] == 3 and c2["cues"] == [] and c2.get("forceClear") is True




def test_invalid_command_and_cr_request_get_structured_error(remote_env) -> None:
    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect("/ws/remote?role=producer",
                                      headers={"origin": "chrome-extension://abcdef"}) as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                cid = ctl.receive_json()["controllerId"]

                ctl.send_json({"type": "command", "seq": 7, "action": "rm_rf", "value": None})
                assert _receive_within(ctl) == {
                    "type": "notice", "code": "invalid_command", "message": "", "seq": 7}

                ctl.send_json({"type": "cr_request", "reqId": "r1", "op": "nope", "params": {}})
                assert _receive_within(ctl) == {
                    "type": "cr_response", "controllerId": cid, "reqId": "r1", "ok": False,
                    "data": {}, "error": "invalid_request"}

                # sem reqId utilizável não há como casar a resposta: vira aviso
                ctl.send_json({"type": "cr_request", "op": "search"})
                assert _receive_within(ctl) == {
                    "type": "notice", "code": "invalid_command", "message": ""}

                # nada disso chegou ao produtor
                ctl.send_json({"type": "command", "seq": 8, "action": "play", "value": None})
                assert prod.receive_json()["seq"] == 8


# ---------- Protocolo v2: hello/capabilities e broadcast concorrente ----------
def test_protocol_v2_hello_ack_sanitization_and_controller_info(remote_env) -> None:
    from hub import __version__

    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect("/ws/remote?role=producer") as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                welcome = ctl.receive_json()
                assert welcome["producer"]["protocol"] == 1
                assert welcome["producer"]["has_key"] is None

                prod.send_json({
                    "type": "hello",
                    "protocol": 2,
                    "client": "aiyori-extension",
                    "version": "2.3.0",
                    "apiKey": "AIzaSyLEAKED1234567890",
                    "capabilities": {
                        "actions": ["play", "evil", 7, "play", "x" * 100000],
                        "providers": ["groq", "evil_provider", {"a": 1}],
                        "target_langs": ["en", "xx"],
                        "features": ["rtc", "root_shell"],
                        "secret": "gsk_LEAKEDGROQKEY123456",
                    },
                })
                assert _receive_within(prod) == {
                    "type": "hello_ack", "protocol": 2, "hub_version": __version__, "features": [],
                }
                info = {
                    "protocol": 2,
                    "client": "aiyori-extension",
                    "version": "2.3.0",
                    "capabilities": {
                        "actions": ["play"], "providers": ["groq"],
                        "target_langs": ["en"], "features": ["rtc"],
                    },
                    "has_key": None,
                }
                assert _receive_within(ctl) == {"type": "producer_capabilities", **info}

                prod.send_json({"type": "ext_state", "provider": "groq", "providers": [
                    {"id": "groq", "configured": False}]})
                assert _receive_within(ctl)["type"] == "ext_state"
                assert _receive_within(ctl) == {"type": "producer_capabilities", **info, "has_key": False}

                with client.websocket_connect("/ws/remote?role=controller") as late:
                    assert late.receive_json()["producer"] == {**info, "has_key": False}

        # Produtor reconectado não herda capacidades do anterior
        with client.websocket_connect("/ws/remote?role=producer"):
            with client.websocket_connect("/ws/remote?role=controller") as ctl2:
                assert ctl2.receive_json()["producer"]["protocol"] == 1


def test_protocol_legacy_producer_defaults_and_malformed_hello(remote_env) -> None:
    from hub import remote_routes as rr

    app, _ = remote_env
    with TestClient(app) as client:
        with client.websocket_connect("/ws/remote?role=controller") as early:
            assert early.receive_json()["producer"] is None
        with client.websocket_connect("/ws/remote?role=producer") as prod:
            with client.websocket_connect("/ws/remote?role=controller") as ctl:
                producer = ctl.receive_json()["producer"]
                assert producer["protocol"] == 1
                assert producer["capabilities"]["actions"] == sorted(rr.ALLOWED_ACTIONS)
                assert producer["capabilities"]["providers"] == sorted(rr.ALLOWED_EXT_PROVIDERS)
                assert producer["capabilities"]["target_langs"] == sorted(rr.ALLOWED_TARGET_LANGS)

                prod.send_json({"type": "ext_state", "provider": "offline"})
                assert _receive_within(ctl)["type"] == "ext_state"
                got = _receive_within(ctl)
                assert got["protocol"] == 1 and got["has_key"] is True

            assert _receive_within(prod)["type"] == "rtc_leave"
            # hello inválido é ignorado: sem ack, continua protocolo 1
            for bad in ({"protocol": "2"}, {"protocol": True}, {"protocol": 1}, {}):
                prod.send_json({"type": "hello", **bad})
            prod.send_json({"type": "ping"})
            assert _receive_within(prod)["type"] == "pong"

            # capabilities malformadas caem no conjunto padrão
            prod.send_json({"type": "hello", "protocol": 99, "client": "x" * 500,
                            "version": "<script>", "capabilities": "tudo"})
            assert _receive_within(prod)["protocol"] == 2
            with client.websocket_connect("/ws/remote?role=controller") as ctl3:
                producer = ctl3.receive_json()["producer"]
                assert producer["protocol"] == 2
                assert producer["client"] == "" and producer["version"] == ""
                assert producer["capabilities"]["actions"] == sorted(rr.ALLOWED_ACTIONS)


def test_broadcast_is_concurrent_and_drops_stuck_controller(monkeypatch: pytest.MonkeyPatch) -> None:
    from hub import remote_routes as rr

    monkeypatch.setattr(rr, "SEND_TIMEOUT_S", 0.3)

    class Fake:
        def __init__(self, stuck: bool = False) -> None:
            self.stuck, self.got, self.closed = stuck, [], False

        async def send_json(self, payload: dict) -> None:
            if self.stuck and payload["type"] != "welcome" and payload.get("code") != "producer_offline":
                await asyncio.sleep(60)
            self.got.append(payload)

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed = True

    async def run() -> None:
        broker = rr.RemoteBroker()
        stuck, fast = Fake(stuck=True), Fake()
        await broker.attach_controller(stuck)
        await broker.attach_controller(fast)
        task = asyncio.create_task(broker.broadcast_controllers({"type": "state_sync"}))
        await asyncio.sleep(0.05)
        assert fast.got[-1] == {"type": "state_sync"}
        assert not task.done()
        await asyncio.wait_for(task, 2.0)
        assert stuck.closed and not fast.closed
        assert broker.stats()["controllers"] == 1

    asyncio.run(run())
