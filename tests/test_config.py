import pytest

from autoseguro import config


def test_sem_credencial_explica_o_que_fazer(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load_dotenv", lambda: None)
    monkeypatch.setenv("HOME", str(tmp_path))  # ignora login salvo na maquina
    for nome in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(nome, raising=False)
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY"):
        config.criar_agente()
