"""Configuración desde la app: claves (.env), oraqlo.toml, diagnóstico y rutas de la API."""

from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

from oraqlo.config import load_config
from oraqlo.services.userconfig import ConfigError, apply_changes, key_hint, set_secret
from test_api import env  # noqa: F401  (fixture compartida)

REMOTE = {"X-Forwarded-For": "100.64.0.2", "Tailscale-User-Login": "yo@github"}


@pytest.fixture
def clean_env(monkeypatch):
    for var in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OLLAMA_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var)


def test_key_hint_no_revela_la_clave():
    assert key_hint("sk-ant-api03-abcdefghijklmnop") == "sk-a…mnop"
    assert key_hint("abc") == "…bc"
    assert key_hint(None) is None


def test_guardar_y_quitar_clave(tmp_path, clean_env):
    set_secret(tmp_path, "OPENAI_API_KEY", " sk-123456789 ", {"OPENAI_API_KEY"})
    assert os.environ["OPENAI_API_KEY"] == "sk-123456789"
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert 'OPENAI_API_KEY="sk-123456789"' in text
    set_secret(tmp_path, "OPENAI_API_KEY", None, {"OPENAI_API_KEY"})
    assert "OPENAI_API_KEY" not in os.environ
    assert "OPENAI_API_KEY" not in (tmp_path / ".env").read_text(encoding="utf-8")


def test_no_se_escriben_variables_arbitrarias(tmp_path, clean_env):
    with pytest.raises(ConfigError):
        set_secret(tmp_path, "PATH", "x", {"OPENAI_API_KEY"})
    with pytest.raises(ConfigError):
        set_secret(tmp_path, "OPENAI_API_KEY", "a\nB=c", {"OPENAI_API_KEY"})
    assert not (tmp_path / ".env").exists()


def test_editar_toml_conserva_comentarios(tmp_path):
    (tmp_path / "oraqlo.toml").write_text(
        '# mis notas\n[roles.juez]\nmodel = "x"  # el juez\n', encoding="utf-8"
    )
    config = apply_changes(
        tmp_path,
        {
            "roles": {"default": {"provider": "openai"}, "juez": {"model": None}},
            "updates_mode": "notify",
            "allowed_users": ["yo@github", " "],
        },
    )
    text = (tmp_path / "oraqlo.toml").read_text(encoding="utf-8")
    assert "# mis notas" in text
    assert config.role("juez").provider == "openai"
    assert config.updates.mode == "notify"
    assert config.server.allowed_users == ["yo@github"]
    assert load_config(home=tmp_path).updates.mode == "notify"


def test_cambio_invalido_no_toca_el_archivo(tmp_path):
    (tmp_path / "oraqlo.toml").write_text('[updates]\nmode = "auto"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        apply_changes(tmp_path, {"roles": {"juez": {"effort": "muchisimo"}}})
    with pytest.raises(ConfigError):
        apply_changes(tmp_path, {"roles": {"cocinero": {"model": "x"}}})
    assert (tmp_path / "oraqlo.toml").read_text(encoding="utf-8") == '[updates]\nmode = "auto"\n'


# ── API ──────────────────────────────────────────────────────────────────


def test_bienvenida_y_clave_desde_la_app(env):
    client, service, _app, _fake = env
    # Sin claves y con Ollama "disponible" (el fake) no hace falta configurar nada;
    # forzamos el caso real: Ollama local no responde.
    from oraqlo.llm.base import ProviderUnavailableError

    class Down:
        def is_available(self):
            return False

        def list_models(self):
            raise ProviderUnavailableError("sin ollama")

    service.registry.get = lambda name, effort=None: Down()  # type: ignore[method-assign]
    setup = client.get("/api/setup").json()
    assert setup == {
        "ready": False,
        "needs_setup": True,
        "local": True,
        "legacy_imported": False,
    }

    r = client.put("/api/keys/ANTHROPIC_API_KEY", json={"value": "sk-ant-xyz-123456"})
    assert r.status_code == 200
    anthropic = next(p for p in r.json()["providers"] if p["name"] == "anthropic")
    assert anthropic["key_present"] is True and anthropic["key_hint"] == "sk-a…3456"
    assert "sk-ant-xyz-123456" not in json.dumps(r.json())
    assert client.get("/api/setup").json()["ready"] is True
    assert service.config.role("juez").provider == "anthropic"

    assert client.delete("/api/keys/ANTHROPIC_API_KEY").status_code == 200
    assert client.put("/api/keys/HOME", json={"value": "x"}).status_code == 400


def test_saltar_bienvenida(env):
    client, service, *_ = env
    service.needs_setup = lambda: True  # type: ignore[method-assign]
    assert client.get("/api/setup").json()["needs_setup"] is True
    client.post("/api/setup/skip")
    assert client.get("/api/setup").json()["needs_setup"] is False


def test_ajustes_del_sistema_solo_desde_el_pc(env):
    client, *_ = env
    for method, url, body in [
        ("put", "/api/keys/OPENAI_API_KEY", {"value": "sk-x"}),
        ("put", "/api/config", {"updates_mode": "off"}),
        ("post", "/api/import-legacy", {"files": {}}),
        ("put", "/api/server/tailscale", {"enabled": True}),
    ]:
        r = client.request(method, url, json=body, headers=REMOTE)
        assert r.status_code == 403, url
        assert "PC" in r.json()["detail"]
    assert client.get("/api/setup", headers=REMOTE).json()["local"] is False


def test_config_por_api_recarga_sin_reiniciar(env):
    client, service, *_ = env
    r = client.put(
        "/api/config",
        json={
            "roles": {"default": {"provider": "openai", "model": "gpt-5"}},
            "updates_mode": "notify",
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["roles"] == {"default": {"provider": "openai", "model": "gpt-5"}}
    assert service.config.role("estratega").model == "gpt-5"
    assert client.get("/api/health").json()["update"]["mode"] == "notify"
    bad = client.put("/api/config", json={"roles": {"juez": {"provider": "inventado"}}})
    assert bad.status_code == 400


def test_diagnostico_y_prueba_de_proveedor(env):
    client, *_ = env
    doctor = client.get("/api/doctor").json()
    assert doctor["ok"] is True
    assert {c["name"] for c in doctor["checks"]} >= {"Configuración", "Base de datos"}
    assert client.post("/api/providers/ollama-local/test").json()["ok"] is True
    assert client.post("/api/providers/nada/test").status_code == 404


def test_importar_historial_subiendo_archivos(env, tmp_path):
    from oraqlo.memory.store import JsonLedger
    from test_config_store import _forecast

    client, *_ = env
    legacy = tmp_path / "legacy" / "oraqlo_ledger.json"
    JsonLedger(legacy).record(_forecast("f1", source="llm"))
    text = legacy.read_text(encoding="utf-8")
    r = client.post("/api/import-legacy", json={"files": {"oraqlo_ledger.json": text}})
    assert r.status_code == 200, r.text
    assert r.json()["open_forecasts"] == 1
    assert client.get("/api/setup").json()["legacy_imported"] is True
    bad = client.post("/api/import-legacy", json={"files": {"otro.json": "{}"}})
    assert bad.status_code == 400


def test_publicar_en_tailscale_desde_la_app(tmp_path, monkeypatch):
    from test_api import _managed_app
    from test_network import fake_tailscale

    ts, calls = fake_tailscale(web={}, frozen=True)  # Tailscale no acepta cambios
    app = _managed_app(tmp_path, monkeypatch, ts)
    with TestClient(app) as client:
        on = client.put("/api/server/tailscale", json={"enabled": True})
        assert on.status_code == 502  # la API comprueba que de verdad quedó publicado
        assert ["serve", "--bg", "--https=8443", "http://127.0.0.1:8765"] in calls

    ts, calls = fake_tailscale(web={443: 9000})  # otra app en la raíz
    app = _managed_app(tmp_path, monkeypatch, ts)
    with TestClient(app) as client:
        on = client.put("/api/server/tailscale", json={"enabled": True}).json()
        assert on["enabled"] is True and on["url"] == "https://pc.tail1.ts.net:8443"
        assert ts.web == {443: 9000, 8443: 8765}
        off = client.put("/api/server/tailscale", json={"enabled": False}).json()
        assert off["enabled"] is False
        assert ts.web == {443: 9000}  # la raíz de la otra app sigue intacta


def test_volver_a_la_version_anterior(tmp_path, monkeypatch):
    from test_api import _managed_app
    from test_network import fake_tailscale

    ts, _ = fake_tailscale()
    app = _managed_app(tmp_path, monkeypatch, ts)
    monkeypatch.setattr(app.state.updater, "rollback", lambda: "0.2.2")
    with TestClient(app) as client:
        r = client.post("/api/update/rollback").json()
        assert r == {"version": "0.2.2", "restarting": True, "detail": "Volviendo a 0.2.2..."}
        assert app.state.restart_requested is True


def test_una_web_cualquiera_no_puede_usar_oraqlo(env):
    client, *_ = env
    # Un sitio malicioso abierto en el PC hace fetch a 127.0.0.1:
    cross = {"Origin": "https://malo.example", "Sec-Fetch-Site": "cross-site"}
    assert client.post("/api/setup/skip", headers=cross).status_code == 403
    assert (
        client.post(
            "/api/push/subscribe", json={}, headers={"Origin": "http://127.0.0.1:8765"}
        ).status_code
        == 403
    )
    assert client.post("/api/setup/skip", headers={"Origin": "null"}).status_code == 403
    # DNS rebinding: llega con su propio dominio en Host.
    assert client.get("/api/health", headers={"Host": "malo.example"}).status_code == 400
    # La propia app (mismo origen) y las lecturas siguen funcionando.
    same = {"Origin": "http://127.0.0.1", "Sec-Fetch-Site": "same-origin"}
    assert client.post("/api/setup/skip", headers=same).status_code == 200
    assert client.get("/api/health", headers=cross).status_code == 200


def test_desde_la_tailnet_funciona_pero_no_reinicia_ni_hace_rollback(env):
    client, *_ = env
    phone = {**REMOTE, "Host": "pc.tail1.ts.net:8443", "Origin": "https://pc.tail1.ts.net:8443"}
    assert client.get("/api/health", headers=phone).status_code == 200
    assert client.post("/api/setup/skip", headers=phone).status_code == 200
    for method, url, body in [
        ("post", "/api/update/rollback", None),
        ("post", "/api/update/apply", None),
        ("put", "/api/server/port", {"port": 8800}),
    ]:
        r = client.request(method, url, json=body, headers=phone)
        assert r.status_code == 403, url


# ── búsqueda web: su clave se puede poner con cualquier proveedor ─────────


def test_clave_busqueda_web_con_ollama_local(env):
    client, service, *_ = env
    assert service.config.role("default").provider == "ollama-local"
    view = client.get("/api/providers").json()
    assert view["web_search"] == {
        "api_key_env": "OLLAMA_API_KEY",
        "key_present": False,
        "key_hint": None,
    }
    r = client.put("/api/keys/OLLAMA_API_KEY", json={"value": "ollama-key-123456"})
    assert r.status_code == 200, r.text
    assert r.json()["web_search"]["key_present"] is True
    assert r.json()["web_search"]["key_hint"] == "olla…3456"
    assert client.delete("/api/keys/OLLAMA_API_KEY").json()["web_search"]["key_present"] is False


def test_probar_busqueda_web(env, monkeypatch):
    from oraqlo.llm.ollama import OllamaUnavailableError
    from oraqlo.llm.websearch import OllamaWebClient

    client, *_ = env
    sin_clave = client.post("/api/websearch/test").json()
    assert sin_clave["ok"] is False and sin_clave["optional"] is True
    assert "Ajustes" in sin_clave["fix"]

    monkeypatch.setenv("OLLAMA_API_KEY", "k")
    monkeypatch.setattr(OllamaWebClient, "search", lambda self, q, max_results=5: [])
    assert client.post("/api/websearch/test").json()["ok"] is True

    def rechaza(self, q, max_results=5):
        raise OllamaUnavailableError("Autenticación rechazada por la búsqueda web (HTTP 401)")

    monkeypatch.setattr(OllamaWebClient, "search", rechaza)
    mal = client.post("/api/websearch/test").json()
    assert mal["ok"] is False and "401" in mal["detail"]


def test_diagnostico_sin_clave_de_busqueda_no_es_un_fallo(env):
    client, *_ = env
    doctor = client.get("/api/doctor").json()
    web = next(c for c in doctor["checks"] if c["name"] == "Investigación web")
    assert web["ok"] is False and web["optional"] is True
    assert doctor["ok"] is True  # opcional: avisa, pero no marca el diagnóstico


def test_sin_clave_de_busqueda_el_job_avisa_con_codigo(env):
    _, service, *_ = env
    events: list[tuple[str, dict]] = []
    assert service.research("¿Lloverá?", 7, emit=lambda t, d: events.append((t, d))) is None
    assert (
        "log",
        {
            "msg": "Sin clave de búsqueda web: continúo sin investigar en internet.",
            "level": "warn",
            "code": "no_websearch_key",
        },
    ) in events


def test_copia_de_seguridad_ida_y_vuelta(env, tmp_path):
    from oraqlo.goaltrack import TrackedGoal
    from oraqlo.services.core import OraqloService
    from oraqlo.store import Store
    from test_config_store import _forecast

    client, service, *_ = env
    ledger = service.store.ledger
    ledger.record(_forecast("abierta"))
    ledger.record(_forecast("resuelta"))
    ledger.resolve("resuelta", "Sí")
    brier = ledger.resolved_forecasts[0].brier
    service.store.goals.add(
        TrackedGoal(
            id="g1",
            goal="Correr 10 km",
            created_at="2026-12-01",
            deadline="2027-03-01",
            summary="plan",
            steps=[],
            milestones=[],
        )
    )

    r = client.get("/api/backup.json")
    assert r.status_code == 200
    name = r.headers["content-disposition"].split('filename="')[1].rstrip('"')
    assert name.startswith("oraqlo_backup-") and name.endswith(".json")
    backup = r.json()
    assert backup["format"] == "oraqlo-backup"
    assert "oraqlo_settings.json" not in backup  # los ajustes guardan claves: no salen

    # Otro Oraqlo vacío la carga tal cual, con el Brier de siempre y sin duplicar.
    other = OraqloService(service.config, Store(tmp_path / "otro.db"))
    from oraqlo.api.app import create_app
    from oraqlo.services.network import TailscaleServe

    app = create_app(other, background=False, tailscale=TailscaleServe(exe=""))
    with TestClient(app) as fresh:
        files = {f"{name[:-5]} (1).json": r.text}  # el navegador la renombró
        first = fresh.post("/api/import-legacy", json={"files": files})
        assert first.status_code == 200, first.text
        assert first.json() == {
            "open_forecasts": 1,
            "resolved_forecasts": 1,
            "goals": 1,
            "settings": 0,
        }
        again = fresh.post("/api/import-legacy", json={"files": files}).json()
        assert again["open_forecasts"] == again["resolved_forecasts"] == again["goals"] == 0
    assert [f.id for f in other.store.ledger.open_forecasts] == ["abierta"]
    assert other.store.ledger.resolved_forecasts[0].brier == brier
    assert other.store.goals.get("g1").goal == "Correr 10 km"

    bad = client.post("/api/import-legacy", json={"files": {"oraqlo_backup.json": "{}"}})
    assert bad.status_code == 400 and "copia de seguridad" in bad.json()["detail"]
