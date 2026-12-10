import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from unittest import mock

PLUGIN_PATH = Path(__file__).resolve().parent / "check_agy_memory_mcp"


def _load_plugin():
    loader = importlib.machinery.SourceFileLoader("check_agy_memory_mcp", str(PLUGIN_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


plugin = _load_plugin()


def test_healthy_daemon_wrapper_and_mcp_proc():
    ps_out = "\n".join([
        "1653 1 agy /usr/lib/systemd/systemd --user",
        "576811 1653 agy /home/agy/.local/bin/agy remote-control serve",
        "577049 576811 root sudo -n /usr/local/bin/agy-memory-mcp",
        "577058 577049 root /usr/bin/docker run --rm -i ai-memory:latest ai-memory mcp",
        "577186 577149 10002 /usr/local/bin/python3.12 /usr/local/bin/ai-memory mcp",
    ])
    entries = plugin.parse_ps_output(ps_out)
    code, msg = plugin.evaluate(entries)
    assert code == plugin.OK
    assert "AGY MEMORY MCP OK:" in msg
    assert "agy_daemon=1 memory_mcp=1" in msg


def test_missing_daemon_returns_critical():
    ps_out = "1653 1 agy /usr/lib/systemd/systemd --user\n"
    code, msg = plugin.evaluate(plugin.parse_ps_output(ps_out))
    assert code == plugin.CRITICAL
    assert "daemon not running" in msg
    assert "agy_daemon=0 memory_mcp=0" in msg


def test_daemon_without_mcp_child_returns_critical():
    ps_out = "\n".join([
        "576811 1653 agy /home/agy/.local/bin/agy remote-control serve",
        "577186 577149 10002 /usr/local/bin/python3.12 /usr/local/bin/ai-memory mcp",
    ])
    code, msg = plugin.evaluate(plugin.parse_ps_output(ps_out))
    assert code == plugin.CRITICAL
    assert "no agy-memory-mcp child" in msg
    assert "agy_daemon=1 memory_mcp=0" in msg


def test_wrapper_without_container_process_returns_critical():
    ps_out = "\n".join([
        "576811 1653 agy /home/agy/.local/bin/agy remote-control serve",
        "577049 576811 root sudo -n /usr/local/bin/agy-memory-mcp",
    ])
    code, msg = plugin.evaluate(plugin.parse_ps_output(ps_out))
    assert code == plugin.CRITICAL
    assert "ai-memory mcp process missing" in msg
    assert "agy_daemon=1 memory_mcp=0" in msg


def test_main_returns_unknown_on_ps_error(capsys):
    with mock.patch.object(plugin, "read_process_table", side_effect=RuntimeError("ps failed: exit 1")):
        code = plugin.main()
    out = capsys.readouterr().out
    assert code == plugin.UNKNOWN
    assert "AGY MEMORY MCP UNKNOWN: ps failed: exit 1" in out
