"""AI 연결 설정: .env 읽기, 키가 없을 때 규칙 기반으로 떨어지는지. 실제 API 는 부르지 않는다."""
from hwcopilot import llm


def test_env_file_loads_only_project_keys_and_never_overrides(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# 주석\nANTHROPIC_API_KEY=\"sk-ant-test\"\nHWCOPILOT_USE_AI=1\nPATH=/evil\n"
                 "export HWCOPILOT_X=2\nANTHROPIC_BASE_URL=\n", encoding="utf-8")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("HWCOPILOT_X", raising=False)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.setenv("HWCOPILOT_USE_AI", "0")          # 이미 있는 값은 .env 가 덮지 않는다
    monkeypatch.setenv("PATH", "keep")
    loaded = llm.load_env_file(f)
    assert sorted(loaded) == ["ANTHROPIC_API_KEY", "HWCOPILOT_X"]
    import os
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-test" and os.environ["HWCOPILOT_USE_AI"] == "0"
    assert os.environ["PATH"] == "keep" and "ANTHROPIC_BASE_URL" not in os.environ   # 빈 값은 건너뜀


def test_missing_key_falls_back_to_rules_with_reason(monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HWCOPILOT_USE_AI", "1")
    monkeypatch.setattr(llm, "_has_cli_profile", lambda: False)
    m = llm.LLM()
    assert not m.available() and "API 키" in m.status()
    assert m.json(system="s", prompt="p", schema={}, engine="E1") is None


def test_ai_off_by_flag():
    m = llm.LLM(enabled=False)
    assert not m.available() and "꺼짐" in m.status()


def test_write_env_values_replaces_only_named_lines(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# 견본\nANTHROPIC_API_KEY=\nHWCOPILOT_USE_AI=0\nOTHER=1\n", encoding="utf-8")
    llm.write_env_values({"ANTHROPIC_API_KEY": "sk-ant-abc", "HWCOPILOT_USE_AI": "1", "HWCOPILOT_NEW": "x"}, f)
    assert f.read_text(encoding="utf-8") == ("# 견본\nANTHROPIC_API_KEY=sk-ant-abc\nHWCOPILOT_USE_AI=1\nOTHER=1\n"
                                             "HWCOPILOT_NEW=x\n")
