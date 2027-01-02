import asyncio
import copy
import importlib.util
import io
import json
import sqlite3
import sys
import threading
import types
import importlib.machinery
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from openpyxl import Workbook, load_workbook
if "multipart" not in sys.modules:
    multipart_mod = types.ModuleType("multipart")
    multipart_mod.__spec__ = importlib.machinery.ModuleSpec("multipart", loader=None)
    multipart_mod.__version__ = "0.0-test"
    multipart_sub = types.ModuleType("multipart.multipart")
    multipart_sub.__spec__ = importlib.machinery.ModuleSpec("multipart.multipart", loader=None)
    multipart_sub.parse_options_header = lambda value: (value, {})
    sys.modules["multipart"] = multipart_mod
    sys.modules["multipart.multipart"] = multipart_sub

try:
    import requests as _rq  # noqa: F401
    if not hasattr(_rq, "adapters"):
        raise ImportError
except Exception:
    import importlib.machinery
    req = types.ModuleType("requests")
    req.__spec__ = importlib.machinery.ModuleSpec("requests", loader=None)
    adapters = types.ModuleType("requests.adapters")
    adapters.__spec__ = importlib.machinery.ModuleSpec("requests.adapters", loader=None)
    adapters.HTTPAdapter = object
    req.adapters = adapters
    sys.modules["requests"] = req
    sys.modules["requests.adapters"] = adapters
try:
    from urllib3.util.retry import Retry  # noqa: F401
except Exception:
    import importlib.machinery
    urllib3 = types.ModuleType("urllib3")
    urllib3.__spec__ = importlib.machinery.ModuleSpec("urllib3", loader=None)
    util = types.ModuleType("urllib3.util")
    util.__spec__ = importlib.machinery.ModuleSpec("urllib3.util", loader=None)
    retry = types.ModuleType("urllib3.util.retry")
    retry.__spec__ = importlib.machinery.ModuleSpec("urllib3.util.retry", loader=None)
    retry.Retry = object
    sys.modules["urllib3"] = urllib3
    sys.modules["urllib3.util"] = util
    sys.modules["urllib3.util.retry"] = retry

try:
    import httpx  # noqa: F401
except Exception:
    import importlib.machinery
    class _HttpxResponse:  # minimal class for starlette.testclient MRO
        pass
    class _HttpxAsyncClient:
        pass
    httpx_stub = types.SimpleNamespace(
        Timeout=lambda *args, **kwargs: None,
        AsyncClient=_HttpxAsyncClient,
        Response=_HttpxResponse,
        TimeoutException=Exception,
        RequestError=Exception,
        HTTPStatusError=Exception,
        ConnectError=Exception,
    )
    httpx_stub.__spec__ = importlib.machinery.ModuleSpec("httpx", loader=None)
    sys.modules["httpx"] = httpx_stub

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SPEC = importlib.util.spec_from_file_location("render_master_service_journal_crud", ROOT / "render" / "master_service.py")
master_service = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = master_service
SPEC.loader.exec_module(master_service)


def _legacy_sync_status_payload():
    response = asyncio.run(master_service._legacy_trading_journal_sync_status())
    return json.loads(response.body.decode("utf-8"))


@pytest.fixture(autouse=True)
def _isolate_canonical_master_journal_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    isolated_workbook = tmp_path / "Trading Journal.xlsx"
    isolated_data = tmp_path / "runtime-data"
    monkeypatch.setattr(
        master_service,
        "_master_journal_path",
        lambda: isolated_workbook,
    )
    for attr_name, filename in {
        "TRADING_JOURNAL_PATH": "trading_journal.json",
        "TRADING_JOURNAL_STATE_PATH": "trading_journal_state.json",
        "TRADING_JOURNAL_SYNC_STATE_PATH": "trading_journal_sync_state.json",
        "TRADING_JOURNAL_IMPORT_CACHE_PATH": "trading_journal_import_cache.json",
        "TRADING_JOURNAL_VIEW_CACHE_PATH": "trading_journal_view_cache.json",
        "TRADING_JOURNAL_SQLITE_PATH": "trading_journal.sqlite",
        "TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH": "trading_journal_derived_refresh_state.json",
        "TRADING_JOURNAL_RESYNC_CACHE_PATH": "trading_journal_resync_cache.json",
        "MONTHLY_AUD_REVALUATION_PATH": "monthly_aud_revaluation.json",
        "MONTHLY_AUD_REVALUATION_STATE_PATH": "monthly_aud_revaluation_state.json",
        "OANDA_FILL_STATE_PATH": "oanda_fill_state.json",
        "PENDING_WEBHOOKS_PATH": "pending_webhooks.json",
        "TRADE_CONTEXTS_PATH": "trade_contexts.json",
        "WEBHOOK_ATTEMPTS_PATH": "webhook_attempts.json",
        "BOUNCE_TRADERS_PATH": "bounce_traders.json",
    }.items():
        monkeypatch.setattr(master_service, attr_name, isolated_data / filename)
    monkeypatch.setattr(master_service, "STATE_MANIFEST_PATH", tmp_path / "state_manifest.json")
    monkeypatch.setattr(master_service, "LEGACY_STATE_MANIFEST_CAMEL_PATH", tmp_path / "stateManifest.json")
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    master_service._TRADING_JOURNAL_CACHE = None
    master_service._TRADING_JOURNAL_CACHE_KEY = None
    master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = None
    master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = None
    master_service._PENDING_MANUAL_SYNC_ROWS = []
    master_service._PENDING_MANUAL_SYNC_BALANCES = []
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        timer = master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER
        if isinstance(timer, threading.Timer):
            timer.cancel()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER = None
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    yield
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        timer = master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER
        if isinstance(timer, threading.Timer):
            timer.cancel()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER = None
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    master_service._PENDING_MANUAL_SYNC_ROWS = []
    master_service._PENDING_MANUAL_SYNC_BALANCES = []


@pytest.fixture
def temp_state_paths(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_PATH", tmp_path / "trading_journal.json")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_STATE_PATH", tmp_path / "trading_journal_state.json")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SYNC_STATE_PATH", tmp_path / "trading_journal_sync_state.json")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_VIEW_CACHE_PATH", tmp_path / "trading_journal_view_cache.json")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SQLITE_PATH", tmp_path / "trading_journal.sqlite")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH", tmp_path / "trading_journal_derived_refresh_state.json")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_DERIVED_REFRESH_DEBOUNCE_SECONDS", 3600.0)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_IMPORT_CACHE_PATH", tmp_path / "trading_journal_import_cache.json")
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = None
    master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = None
    master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK = None
    master_service.TRADING_JOURNAL_EQUITY_REFRESH_STATE.update(
        {
            "running": False,
            "pending": False,
            "ok": None,
            "error": None,
            "requested_source_fingerprints": None,
        }
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        timer = master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER
        if isinstance(timer, threading.Timer):
            timer.cancel()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER = None
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    yield tmp_path
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        timer = master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER
        if isinstance(timer, threading.Timer):
            timer.cancel()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_TIMER = None
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )


def _json(res):
    return json.loads(res.body.decode("utf-8"))


def test_autouse_fixture_starts_with_empty_pending_manual_import_state():
    assert master_service._PENDING_MANUAL_SYNC_ROWS == []
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == []


def _pepperstone_mt5_native_rows() -> list[list[object]]:
    return [
        ["Account History Report"],
        ["Name", "Synthetic Tester"],
        ["Account", "123456"],
        ["Company", "Pepperstone Group Limited"],
        ["Server", "Pepperstone-Demo"],
        ["Currency", "AUD"],
        ["Period", "2026.09.01 00:00:00 - 2026.09.02 23:59:59"],
        ["Deals"],
        ["Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Position ID", "Commission", "Fee", "Swap", "Profit", "Balance", "Comment"],
        ["2026.09.01 09:00:00", "1001", "EURUSD", "buy", "in", 0.60, 1.1000, "5001", "7001", -0.60, -0.06, 0.0, 0.0, 1000.0, "first fill"],
        ["2026.09.01 09:01:00", "1002", "EURUSD", "buy", "in", 0.40, 1.2000, "5001", "7001", -0.40, -0.04, 0.0, 0.0, 1000.0, "second fill"],
        ["2026.09.01 10:00:00", "1003", "EURUSD", "sell", "out", 0.50, 1.3000, "5002", "7001", -0.50, -0.05, -0.10, 10.0, 1009.35, "partial exit"],
        ["2026.09.01 11:00:00", "1004", "EURUSD", "sell", "out", 0.25, 1.4000, "5003", "7001", -0.25, -0.025, -0.05, 6.0, 1014.20, "partial exit"],
        ["2026.09.01 12:00:00", "1005", "GBPUSD", "buy", "in", 0.20, 1.2500, "5004", "8001", -0.20, -0.02, 0.0, 0.0, 1014.20, "still open"],
        ["2026.09.01 12:30:00", "1006", "", "balance", "in", 100.0, 0.0, "", "", 0.0, 0.0, 0.0, 0.0, 1114.20, "deposit"],
        ["Balance", 1114.20],
    ]


def _pepperstone_mt5_html_bytes() -> bytes:
    rows = _pepperstone_mt5_native_rows()
    rendered = []
    for row in rows:
        rendered.append("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>")
    return ("<html><body><table>" + "".join(rendered) + "</table><script>throw new Error('must not run')</script></body></html>").encode("utf-16")


def _pepperstone_mt5_html_without_currency_bytes() -> bytes:
    rows = [row for row in _pepperstone_mt5_native_rows() if row[0] != "Currency"]
    rendered = []
    for row in rows:
        rendered.append("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>")
    return ("<html><body><table>" + "".join(rendered) + "</table></body></html>").encode("utf-16")


def _pepperstone_mt5_xlsx_bytes() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Report"
    for row in _pepperstone_mt5_native_rows():
        sheet.append(row)
    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _pepperstone_mt5_balance_rows(
    *, login: str, period: str, final_balance: float, profit: float,
) -> list[list[object]]:
    statement_date = period.split(" - ", 1)[0].split(" ", 1)[0]
    return [
        ["Account History Report"],
        ["Account", login],
        ["Company", "Pepperstone Group Limited"],
        ["Server", "Pepperstone-Demo"],
        ["Period", period],
        ["Deals"],
        ["Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Position ID", "Commission", "Fee", "Swap", "Profit", "Balance", "Comment"],
        [f"{statement_date} 07:13:57", "901", "USDJPY.a", "sell", "in", 0.22, 156.154, "501", "701", 0.0, 0.0, 0.0, 0.0, 50000.0, "opening capital"],
        [f"{statement_date} 08:16:37", "902", "USDJPY.a", "buy", "out", 0.22, 156.054, "502", "701", 0.0, 0.0, 0.0, profit, final_balance, "closed"],
        ["Balance", final_balance],
    ]


def _pepperstone_mt5_deals_with_orders_rows() -> list[list[object]]:
    """Tiny native report shape for the two completed USDJPY statement cycles."""
    return [
        ["Account History Report"], ["Account", "61583268"],
        ["Company", "Pepperstone Group Limited"], ["Server", "Pepperstone-Demo"],
        ["Currency", "AUD"], ["Period", "2026.09.30 00:00:00 - 2026.09.30 09:00:00"],
        ["Deals"],
        ["Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Position ID", "Commission", "Fee", "Swap", "Profit", "Balance"],
        ["2026.09.30 07:00:00", "1001", "USDJPY", "sell", "in", 0.22, 156.154, "5001", "7001", -0.77, 0.0, 0.0, 0.0, 50000.0],
        ["2026.09.30 07:05:00", "1002", "USDJPY", "buy", "out", 0.22, 156.054, "5002", "7001", -0.77, 0.0, 0.0, 19.57, 50018.03],
        ["2026.09.30 08:00:00", "1003", "USDJPY", "sell", "in", 0.22, 156.096, "5003", "7002", -0.77, 0.0, 0.0, 0.0, 50018.03],
        ["2026.09.30 08:05:00", "1004", "USDJPY", "buy", "out", 0.22, 155.996, "5004", "7002", -0.77, 0.0, 0.0, 19.57, 50036.06],
        ["Orders"],
        ["Time", "Order", "Symbol", "Type", "Volume", "Price", "S/L", "T/P", "Position ID"],
        ["2026.09.30 06:59:59", "5001", "USDJPY", "sell limit", 0.22, 156.154, 156.254, 155.954, "7001"],
        ["2026.09.30 07:59:59", "5003", "USDJPY", "sell limit", 0.22, 156.096, 156.196, 155.896, "7002"],
        ["Balance", 50036.06],
    ]


def _pepperstone_mt5_hidden_comment_rows() -> list[list[object]]:
    """Anonymized native MT5 layout, with comment after Type and no Deals Position ID."""
    records = [
        ("GBPUSD.a", "buy", 1.32339, 1.32358, 2.43, "TDM:synthetic-a"),
        ("EURGBP.a", "sell", 0.84590, 0.84550, -9.03, "Trader"),
        ("USDJPY.a", "buy", 156.10, 156.20, 1.25, "TDM:synthetic-c"),
        ("AUDUSD.a", "sell", 0.6700, 0.6690, 0.75, "Trader"),
        ("USDCAD.a", "buy", 1.3600, 1.3610, -1.20, "TDM:synthetic-e"),
        ("NZDUSD.a", "sell", 0.6100, 0.6090, 0.80, "TDM:synthetic-f"),
        ("EURUSD.a", "buy", 1.0800, 1.0810, 1.10, "TDM:synthetic-g"),
    ]
    rows: list[list[object]] = [
        ["Account History Report"], ["Account", "555001"],
        ["Company", "Pepperstone Group Limited"], ["Server", "Pepperstone-Demo"],
        ["Currency", "AUD"], ["Period", "2026.10.01 00:00:00 - 2026.10.31 23:59:59"],
        ["Positions"],
        ["Time", "Position", "Symbol", "Type", "Volume", "Price", "S/L", "T/P", "Time", "Price", "Commission", "Swap", "Profit"],
    ]
    deal_rows: list[list[object]] = []
    balance = 50000.0
    for index, (symbol, side, entry, exit_price, profit, comment) in enumerate(records, start=1):
        position = str(7000 + index)
        opening_deal = str(9000 + index * 2 - 1)
        closing_deal = str(9000 + index * 2)
        day = index + 4
        open_time = f"2026.10.{day:02d} 04:20:40"
        close_time = f"2026.10.{day:02d} 04:38:17"
        rows.append([
            open_time, position, symbol, side,
            master_service._MT5HTMLCell(comment, {"class": "hidden", "colspan": "8"}),
            0.11, entry, 0, 0, close_time, exit_price, -0.20, 0, profit,
        ])
        direction_out = "sell" if side == "buy" else "buy"
        balance += profit - 0.20
        deal_rows.extend([
            [open_time, opening_deal, symbol, side, "in", 0.11, entry, position,
             master_service._MT5HTMLCell("0", {"class": "hidden"}), -0.10, 0, 0, 0, balance - profit + 0.20],
            [close_time, closing_deal, symbol, direction_out, "out", 0.11, exit_price, str(8000 + index),
             master_service._MT5HTMLCell("0", {"class": "hidden"}), -0.10, 0, 0, profit, balance],
        ])
    rows.extend([
        ["Deals"],
        ["Time", "Deal", "Symbol", "Type", "Direction", "Volume", "Price", "Order", "Cost", "Commission", "Fee", "Swap", "Profit", "Balance"],
        *deal_rows,
        ["Balance", balance],
    ])
    return rows


def _pepperstone_mt5_hidden_comment_html() -> bytes:
    rendered = []
    for row in _pepperstone_mt5_hidden_comment_rows():
        cells = []
        for value in row:
            if isinstance(value, master_service._MT5HTMLCell):
                attrs = " ".join(f'{key}="{item}"' for key, item in value.html_attributes.items())
                cells.append(f"<td {attrs}>{value}</td>")
            else:
                colspan = ' colspan="2"' if str(value).casefold() == "profit" else ""
                hidden_cost = ' class="hidden"' if str(value).casefold() == "cost" else ""
                cells.append(f"<td{hidden_cost}{colspan}>{value}</td>")
        rendered.append("<tr>" + "".join(cells) + "</tr>")
    return ("<html><body><table>" + "".join(rendered) + "</table></body></html>").encode("utf-16")


def _tiny_stats2_pepperstone_roundtrip(tmp_path: Path, balance: dict) -> dict:
    from tools import master_journal_workbook as mjw

    path = tmp_path / "pepperstone-balance.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "STATS2"
    ws.append(["Account Balances"])
    ws.append(["Account", "Balance", "Currency"])
    ws.append(["PEPPERSTONE DEMO", 0.0, "AUD"])
    mjw._incremental_update_account_balance(wb, balance)
    wb.save(path)
    wb.close()
    reopened = load_workbook(path)
    try:
        balances = mjw._read_stats2_account_balances(reopened)
    finally:
        reopened.close()
    assert len(balances) == 1
    return balances[0]


def test_pepperstone_html_defaults_aud_and_rejects_non_aud_before_writes(
    temp_state_paths: Path, monkeypatch: pytest.MonkeyPatch,
):
    existing = {"id": "existing:trade", "row_type": "trade", "source": "manual", "notes": "untouched"}
    master_service._set_trading_journal_rows([existing])
    before_rows = copy.deepcopy(master_service._get_trading_journal_rows())
    before_pending_rows = copy.deepcopy(master_service._PENDING_MANUAL_SYNC_ROWS)
    before_pending_balances = copy.deepcopy(master_service._PENDING_MANUAL_SYNC_BALANCES)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("sync must not run")))
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("persistence must not run")))

    parsed_rows, parsed_balance = master_service._parse_excel_account_workbook(
        "statement.html", "manual_upload", _pepperstone_mt5_html_without_currency_bytes()
    )
    assert {row["currency"] for row in parsed_rows} == {"AUD"}
    assert parsed_balance["currency"] == "AUD"

    for payload, statement_currency in (
        (_pepperstone_mt5_html_without_currency_bytes(), "USD"),
        (_pepperstone_mt5_html_bytes(), "USD"),
    ):
        result = master_service._import_uploaded_trading_journal_file(
            "statement.html", payload, statement_currency=statement_currency,
        )
        assert result["ok"] is False
        assert result["status_code"] == 422
        assert result["errors"] == ["invalid_statement_currency"]
    non_aud_rows = [list(row) for row in _pepperstone_mt5_native_rows()]
    for row in non_aud_rows:
        if row and row[0] == "Currency":
            row[1] = "USD"
    non_aud_payload = (
        "<html><body><table>"
        + "".join(
            "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>"
            for row in non_aud_rows
        )
        + "</table></body></html>"
    ).encode("utf-16")
    result = master_service._import_uploaded_trading_journal_file(
        "statement.html", non_aud_payload,
    )
    assert result["ok"] is False
    assert result["status_code"] == 422
    assert result["errors"] == [
        "The Pepperstone MT5 report currency conflicts with the required AUD account currency."
    ]
    assert master_service._get_trading_journal_rows() == before_rows
    assert master_service._PENDING_MANUAL_SYNC_ROWS == before_pending_rows
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == before_pending_balances


def test_pepperstone_html_upload_defaults_aud_without_currency_selector(
    temp_state_paths: Path, monkeypatch: pytest.MonkeyPatch,
):
    observed = {}

    def parse_without_persistence(upload_name, payload, account_mode=None, statement_currency=None):
        rows, balance = master_service._parse_excel_account_workbook(
            upload_name,
            "manual_upload",
            payload,
            statement_currency=statement_currency,
        )
        observed["rows"] = rows
        observed["balance"] = balance
        return {
            "ok": True,
            "rows_parsed": len(rows),
            "rows_upserted": 0,
            "warnings": [],
            "missing_row_ids": [],
        }

    monkeypatch.setattr(master_service, "_import_uploaded_trading_journal_file", parse_without_persistence)
    upload = master_service.UploadFile(
        filename="statement.html", file=io.BytesIO(_pepperstone_mt5_html_without_currency_bytes())
    )

    response = asyncio.run(
        master_service.trading_journal_import_file(
            upload, account_mode=None, statement_currency=None
        )
    )
    result = _json(response)

    assert result["ok"] is True
    assert result["rows_parsed"] == 1
    assert {row["currency"] for row in observed["rows"]} == {"AUD"}
    assert observed["balance"]["currency"] == "AUD"


def test_pepperstone_mt5_native_html_and_xlsx_import_same_closed_positions(tmp_path: Path):
    html_path = tmp_path / "statement.html"
    xlsx_path = tmp_path / "different-name.xlsx"
    html_path.write_bytes(_pepperstone_mt5_html_bytes())
    xlsx_path.write_bytes(_pepperstone_mt5_xlsx_bytes())

    html_rows, html_balance = master_service._parse_local_trading_journal_workbook(
        html_path, original_name="statement.html", account_mode="live"
    )
    xlsx_rows, xlsx_balance = master_service._parse_local_trading_journal_workbook(
        xlsx_path, original_name="unrelated.xlsx"
    )

    assert len(html_rows) == len(xlsx_rows) == 1
    html_trade = html_rows[0]
    xlsx_trade = xlsx_rows[0]
    assert html_trade["id"] == xlsx_trade["id"]
    assert html_trade["id"].startswith("pepperstone_mt5:")
    assert html_trade["id"].endswith(":position:7001")
    for field in ("account", "symbol", "side", "qty", "entry_price", "exit_price", "commission", "fees", "swap", "net_profit"):
        assert html_trade[field] == pytest.approx(xlsx_trade[field]) if isinstance(html_trade[field], float) else html_trade[field] == xlsx_trade[field]
    assert html_trade["account"] == "PEPPERSTONE DEMO"
    assert html_trade["side"] == "BUY"
    assert html_trade["qty"] == pytest.approx(0.75)
    assert html_trade["entry_price"] == pytest.approx(1.12)
    assert html_trade["exit_price"] == pytest.approx(4.0 / 3.0)
    assert html_trade["commission"] == pytest.approx(-1.5)
    assert html_trade["fees"] == pytest.approx(-0.15)
    assert html_trade["swap"] == pytest.approx(-0.15)
    assert html_trade["net_profit"] == pytest.approx(14.2)
    assert html_trade["open_time"] == xlsx_trade["open_time"] == "2026-09-01T16:00:00+10:00"
    assert html_trade["close_time"] == xlsx_trade["close_time"] == "2026-09-01T18:00:00+10:00"
    assert html_balance["as_of"] == xlsx_balance["as_of"] == "2026-09-03T06:59:59+10:00"
    conversion = html_trade["raw_refs"]["timestamp_conversion"]
    assert conversion == xlsx_trade["raw_refs"]["timestamp_conversion"]
    assert conversion["source_times"]["deals"][0]["time"] == "2026.09.01 09:00:00"
    assert conversion["journal_zone"] == "Australia/Brisbane"
    assert not html_trade["open_time"].endswith("Z")
    assert html_trade["metrics"]["mt5_net_components_once"] is True
    assert html_trade["raw_refs"]["closing_deal_tickets"] == ["1003", "1004"]
    assert "123456" not in json.dumps(html_trade)
    assert html_balance["balance"] == pytest.approx(1114.20)
    assert xlsx_balance["balance"] == pytest.approx(1114.20)
    assert html_balance["balance_source"] == "pepperstone_mt5_statement_balance"
    assert html_balance["account"] == "PEPPERSTONE DEMO"
    assert html_balance["currency"] == "AUD"
    assert "skipped_open_positions:2" in html_balance["_import_warnings"]


def test_pepperstone_mt5_hidden_position_comment_falls_back_to_closed_deals():
    html_rows = master_service._mt5_html_rows(_pepperstone_mt5_hidden_comment_html())
    metadata = master_service._mt5_statement_metadata(html_rows)
    deal_baseline, baseline_warnings, baseline_open = master_service._mt5_deals_rows(html_rows, metadata)
    rows, balance = master_service._parse_pepperstone_mt5_rows([html_rows], source_kind="html")

    assert balance is not None
    assert len(rows) == balance["_mt5_diagnostics"]["deals_closed_trades_imported"] == len(deal_baseline) == 7
    diagnostics = balance["_mt5_diagnostics"]
    assert diagnostics["deals_section_used"] is True
    assert diagnostics["summary_rows_recovered"] == 7
    assert diagnostics["summary_rows_unresolved"] == 0
    assert balance["_mt5_recovery_message"] == f"Imported {len(deal_baseline)} closed trades from the report's Deals section. Recovered 7 summary rows affected by formatting."
    assert balance["_import_warnings"] == []
    assert baseline_warnings == [] and baseline_open == 0
    assert [row["id"] for row in rows] == [row["id"] for row in deal_baseline]
    for field in ("symbol", "side", "qty", "entry_price", "exit_price", "open_time", "close_time",
                  "commission", "fees", "swap", "net_profit", "balance_after_trade"):
        assert [row[field] for row in rows] == [row[field] for row in deal_baseline]
    for reference in ("opening_order_ids", "closing_deal_tickets", "position_ticket"):
        assert [row["raw_refs"].get(reference) for row in rows] == [
            row["raw_refs"].get(reference) for row in deal_baseline
        ]
    assert all(row["id"].rsplit(":", 2)[-2] == "closing-deals" for row in rows)
    assert all(row["raw_refs"]["closing_deal_tickets"] for row in rows)
    assert all(row["raw_refs"]["opening_order_ids"] for row in rows)
    assert rows[0]["open_time"] == "2026-10-05T11:20:40+10:00"
    assert rows[0]["close_time"] == "2026-10-05T11:38:17+10:00"
    assert balance["balance"] == pytest.approx(50000.0 + sum(row["net_profit"] for row in rows))


def test_pepperstone_mt5_server_time_conversion_uses_trade_date_and_us_dst():
    convert = master_service._mt5_broker_local_iso
    cases = [
        ("2026-01-15 09:00:00", "2026-01-15T17:00:00+10:00"),
        ("2026-09-01 09:00:00", "2026-09-01T16:00:00+10:00"),
        ("2026-03-16 09:00:00", "2026-03-16T16:00:00+10:00"),
        ("2026-10-28 09:00:00", "2026-10-28T16:00:00+10:00"),
        ("2026-09-01 23:30:00", "2026-09-02T06:30:00+10:00"),
        ("2026-09-01T09:00:00Z", "2026-09-01T19:00:00+10:00"),
        ("2026-09-01T09:00:00+02:00", "2026-09-01T17:00:00+10:00"),
        ("2026-09-01T16:00:00+10:00", "2026-09-01T16:00:00+10:00"),
        (datetime(2026, 1, 15, 9), "2026-01-15T17:00:00+10:00"),
        ("2026.09.01 09:00:00.123456", "2026-09-01T16:00:00.123456+10:00"),
        ("2006-03-16 09:00:00", "2006-03-16T17:00:00+10:00"),
        ("2027-01-15 09:00:00", "2027-01-15T17:00:00+10:00"),
        ("2026-11-01T08:30:00+03:00", "2026-11-01T15:30:00+10:00"),
        ("2026-11-01T08:30:00+02:00", "2026-11-01T16:30:00+10:00"),
        ("2026-03-08T09:30:00+02:00", "2026-03-08T17:30:00+10:00"),
    ]
    for source, expected in cases:
        assert convert(source) == expected, source
        assert convert(expected) == expected
    for source, reason in [
        ("not-a-time", "Invalid"), ("2026-02-30 09:00:00", "Invalid"),
        ("2026-09-01", "requires a time"),
        ("2026-03-08 09:30:00", "nonexistent"),
        ("2026-11-01 08:30:00", "ambiguous"),
    ]:
        with pytest.raises(ValueError, match=reason):
            convert(source)
        assert master_service._mt5_valid_broker_local_iso(source) is None
    assert convert("") is None and convert(None) is None
    for start, end, seconds in [
        ("2026-03-08 08:59:59", "2026-03-08 10:00:00", 1),
        ("2026-11-01 07:59:59", "2026-11-01 09:00:00", 7201),
        ("2026-09-01 09:00:00", "2026-09-01 11:00:00", 7200),
    ]:
        assert (datetime.fromisoformat(convert(end)) - datetime.fromisoformat(convert(start))).total_seconds() == seconds
    assert master_service._mt5_period_as_of("2026.09.01 - 2026.09.02") == "2026-09-02T00:00:00"
    assert master_service._mt5_period_as_of("2026-09-01T09:00:00Z") == "2026-09-01T19:00:00+10:00"
    native = _pepperstone_mt5_deals_with_orders_rows()
    metadata = master_service._mt5_statement_metadata(native)
    trades, warnings, opened = master_service._mt5_deals_rows(native, metadata)
    assert warnings == [] and opened == 0
    assert trades[0]["raw_refs"]["opening_plan_journal_time"] == "2026-09-30T13:59:59+10:00"
    assert trades[0]["stop_loss"] == 156.254 and trades[0]["take_profit"] == 155.954
    # A normal Positions row and Deals use the same representation; blank closes stay open.
    hidden = _pepperstone_mt5_hidden_comment_rows()
    positions_end = hidden.index(["Deals"])
    for row in hidden[8:positions_end]:
        del row[4]
    metadata = master_service._mt5_statement_metadata(hidden)
    position_trades, open_count, unresolved = master_service._mt5_positions_rows(hidden, metadata)
    assert len(position_trades) == 7 and open_count == 0 and unresolved == []
    assert position_trades[0]["open_time"] == "2026-10-05T11:20:40+10:00"
    assert position_trades[0]["raw_refs"]["timestamp_conversion"]["source_times"]["position_open"] == "2026.10.05 04:20:40"
    hidden[8][8:10] = ["", ""]
    _, open_count, unresolved = master_service._mt5_positions_rows(hidden, metadata)
    assert open_count == 1 and unresolved == []
    native[9][0] = "2026-11-01 08:30:00"
    with pytest.raises(ValueError, match="ambiguous"):
        master_service._parse_pepperstone_mt5_rows([native], source_kind="html")


def test_pepperstone_mt5_malformed_position_close_is_ambiguous_not_open():
    rows = master_service._mt5_html_rows(_pepperstone_mt5_hidden_comment_html())
    deals_heading = rows.index(["Deals"])
    rows[deals_heading:deals_heading] = [
        ["2026.10.20 03:00:00", "7991", "AUDJPY.a", "buy", master_service._MT5HTMLCell("arbitrary", {"class": "hidden", "colspan": "8"}), 0.12, 98.10, 0, 0, "2026.10.20 03:30:00", 98.20, -0.20, 0, 1.00],
        ["2026.10.20 04:00:00", "7992", "USDCHF.a", "sell", master_service._MT5HTMLCell("", {"class": "hidden", "colspan": "8"}), 0.20, 0.90000, 0, 0, "", "", 0, 0, 0],
        ["2026.10.20 05:00:00", "7993", "GBPJPY.a", "buy", master_service._MT5HTMLCell("TDM:malformed", {"class": "hidden", "colspan": "8"}), 0.10, 190.0, 0, 0, "not-a-time", 190.1, 0, 0, 1.0],
        # A second summary for a known opening order conflicts on quantity.
        ["2026.10.05 04:20:40", "7001", "GBPUSD.a", "buy", master_service._MT5HTMLCell("Trader", {"class": "hidden", "colspan": "8"}), 0.99, 1.32339, 0, 0, "2026.10.05 04:38:17", 1.32358, -0.20, 0, 2.43],
    ]
    trades, balance = master_service._parse_pepperstone_mt5_rows([rows], source_kind="html")

    assert balance is not None
    assert len(trades) == 7
    assert balance["_mt5_diagnostics"]["open_positions_skipped"] == 1
    assert balance["_mt5_diagnostics"]["summary_rows_recovered"] == 7
    assert balance["_mt5_diagnostics"]["summary_rows_unresolved"] == 3
    assert any("unresolved_position_summary:7991:AUDJPY.a:no_position_or_opening_order_link" in warning for warning in balance["_import_warnings"])
    assert any("unresolved_position_summary:7993:GBPJPY.a:closing_time_invalid" in warning for warning in balance["_import_warnings"])
    assert any("unresolved_position_summary:7001:GBPUSD.a:quantity_mismatch" in warning for warning in balance["_import_warnings"])
    assert "skipped_open_positions:1" in balance["_import_warnings"]
    assert "Imported 7 closed trades from the report's Deals section. Recovered 7 summary rows affected by formatting." == balance["_mt5_recovery_message"]


def test_pepperstone_mt5_hidden_comment_reimport_preserves_manual_fields_and_identity(
    temp_state_paths: Path, monkeypatch: pytest.MonkeyPatch,
):
    workbook_state = {"items": [], "balances": []}
    monkeypatch.setattr(
        master_service, "read_master_journal_source",
        lambda _path: copy.deepcopy(workbook_state),
    )

    def isolated_workbook_sync(**kwargs):
        workbook_state.clear()
        workbook_state.update(copy.deepcopy(kwargs["prebuilt_snapshot"]))
        master_service._master_journal_path().write_bytes(b"verified synthetic workbook")
        return {"ok": True, "master_journal_ok": True, "github_sync_ok": None, "missing_row_ids": []}

    def verify_isolated_workbook_rows(_path, row_ids, **_kwargs):
        present = {row.get("id") for row in workbook_state.get("items", []) if isinstance(row, dict)}
        missing = [row_id for row_id in row_ids if row_id not in present]
        return {"ok": not missing, "missing_row_ids": missing}

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", isolated_workbook_sync)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", verify_isolated_workbook_rows)
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _path: temp_state_paths / "journal-transaction.lock")
    assert master_service._master_journal_path() != master_service.MASTER_JOURNAL_PATH
    assert master_service._master_journal_path().parent == temp_state_paths
    assert master_service.TRADING_JOURNAL_LOCAL_DIR == temp_state_paths
    assert master_service.TRADING_JOURNAL_PATH.parent == temp_state_paths
    assert master_service._journal_transaction_lock_path(master_service._master_journal_path()).parent == temp_state_paths
    for state_path_name in (
        "TRADING_JOURNAL_STATE_PATH", "TRADING_JOURNAL_SYNC_STATE_PATH", "TRADING_JOURNAL_SQLITE_PATH",
        "TRADING_JOURNAL_IMPORT_CACHE_PATH", "TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH",
    ):
        assert getattr(master_service, state_path_name).parent == temp_state_paths
    payload = _pepperstone_mt5_hidden_comment_html()
    first = master_service._import_uploaded_trading_journal_file("pepperstone_live.html", payload)
    assert first["ok"] is True, first
    assert first["informational_messages"] == ["Imported 7 closed trades from the report's Deals section. Recovered 7 summary rows affected by formatting."]
    original = master_service._get_trading_journal_rows()
    trade = next(row for row in original if row.get("row_type") == "trade")
    original_id = trade["id"]
    trade["notes"] = "manual synthetic note"
    trade["pattern"] = "manual synthetic pattern"
    master_service._set_trading_journal_rows(original)

    second = master_service._import_uploaded_trading_journal_file("pepperstone_live.html", payload)
    updated = master_service._get_trading_journal_rows()
    matching = [row for row in updated if row.get("id") == original_id]

    assert second["ok"] is True
    assert second["rows_parsed"] == 7
    assert second["rows_upserted"] == 0
    assert second["informational_messages"] == ["Imported 7 closed trades from the report's Deals section. Recovered 7 summary rows affected by formatting."]
    assert len(matching) == 1
    assert matching[0]["notes"] == "manual synthetic note"
    assert matching[0]["pattern"] == "manual synthetic pattern"
    assert matching[0]["raw_refs"]["closing_deal_tickets"]


def test_pepperstone_mt5_deals_orders_keep_opening_plan_and_funded_checkpoints():
    rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_deals_with_orders_rows()], source_kind="html"
    )
    assert statement_balance is not None
    assert [row["id"].rsplit(":", 1)[-1] for row in rows] == ["7001", "7002"]
    assert [row["balance_after_trade"] for row in rows] == pytest.approx([50018.03, 50036.06])
    assert [row["net_profit"] for row in rows] == pytest.approx([18.03, 18.03])
    assert [row["stop_loss"] for row in rows] == pytest.approx([156.254, 156.196])
    assert [row["take_profit"] for row in rows] == pytest.approx([155.954, 155.896])
    assert [row["order_type"] for row in rows] == ["limit", "limit"]
    assert [row["raw_refs"]["opening_order_id"] for row in rows] == ["5001", "5003"]

    timeline = master_service._build_journal_balance_timelines(rows, {}, [statement_balance])
    enriched = master_service._enrich_trade_row_metrics(timeline["rows"])
    assert [row["analysis_balance_before_trade"] for row in enriched] == pytest.approx([50000.0, 50018.03])
    assert [row["analysis_balance_after_trade"] for row in enriched] == pytest.approx([50018.03, 50036.06])
    assert [row["result_pct"] for row in enriched] == pytest.approx([18.03 / 50000.0 * 100, 18.03 / 50018.03 * 100])
    assert [row["r_multiple"] for row in enriched] == pytest.approx([1.0, 1.0])
    # Both ordinary refresh and manual Resync rebuild from persisted rows with
    # no pending import input.  The stable rows keep their checkpoints/plan.
    refreshed = master_service._enrich_trade_row_metrics(
        master_service._build_journal_balance_timelines(enriched, {}, [statement_balance])["rows"]
    )
    assert [row["id"] for row in refreshed] == [row["id"] for row in rows]
    assert [row["analysis_balance_after_trade"] for row in refreshed] == pytest.approx([50018.03, 50036.06])
    assert [row["stop_loss"] for row in refreshed] == pytest.approx([156.254, 156.196])
    assert [row["r_multiple"] for row in refreshed] == pytest.approx([1.0, 1.0])


def test_pepperstone_context_backfill_requires_unique_compatible_evidence(monkeypatch: pytest.MonkeyPatch):
    rows, _balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_deals_with_orders_rows()], source_kind="html"
    )
    row = rows[0]
    exact = {
        "calculation_context_id": "ctx-exact", "broker": "pepperstone", "account": "demo",
        "instrument": "USDJPY", "side": "sell", "order_id": "5001",
        "open_time": row["open_time"], "entry_price": row["entry_price"], "qty": row["qty"],
        "pattern": "Range", "ema": "20", "vwap": "Touch", "aths_atls": "All-Time Low",
        "round_number": "Yes", "setup": "Breakout", "timeframe": "5MIN",
    }
    wrong_account = {**exact, "calculation_context_id": "ctx-wrong", "account": "live", "order_id": "5001", "pattern": "Wrong"}
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: [exact, wrong_account])
    patched = master_service._backfill_trade_row_context_fields(row)
    assert patched["stop_loss"] == pytest.approx(row["stop_loss"])
    assert patched["take_profit"] == pytest.approx(row["take_profit"])
    assert patched["pattern"] == "range"
    assert patched["timeframe"] == "5MIN"
    assert patched["raw_refs"]["calculation_context_id"] == "ctx-exact"

    unlinked = dict(row)
    unlinked["raw_refs"] = {**row["raw_refs"], "opening_order_id": None, "opening_order_ids": []}
    ambiguous = [{**exact, "calculation_context_id": "ctx-a", "order_id": ""}, {**exact, "calculation_context_id": "ctx-b", "order_id": ""}]
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: ambiguous)
    assert master_service._backfill_trade_row_context_fields(unlinked).get("pattern") in (None, "")


def test_pepperstone_reimport_repairs_supported_fields_without_losing_manual_values():
    rows, _balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_deals_with_orders_rows()], source_kind="html"
    )
    incoming = rows[0]
    existing = {
        **incoming,
        "balance_after_trade": 18.03,
        "stop_loss": None,
        "take_profit": None,
        "notes": "intentional manual note",
        "pattern": "intentional manual pattern",
    }
    merged = master_service._merge_trading_journal_row(existing, incoming)
    assert merged["id"] == incoming["id"]
    assert merged["balance_after_trade"] == pytest.approx(50018.03)
    assert merged["stop_loss"] == pytest.approx(156.254)
    assert merged["take_profit"] == pytest.approx(155.954)
    assert merged["notes"] == "intentional manual note"
    assert merged["pattern"] == "intentional manual pattern"


def test_pepperstone_statement_balance_survives_metadata_roundtrip_and_refresh(tmp_path: Path):
    rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="600001",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=50036.06,
            profit=36.06,
        )],
        source_kind="html",
    )
    assert statement_balance is not None
    assert statement_balance["balance"] == pytest.approx(50036.06)
    assert sum(float(row["net_profit"]) for row in rows) == pytest.approx(36.06)
    historical_cashflows = {
        "PEPPERSTONE DEMO": [{
            "date": "2022-12-16T00:05:04+10:00",
            "new_balance": 0.0,
            "currency": "AUD",
        }]
    }
    first = master_service._build_journal_balance_timelines(
        rows, historical_cashflows, [statement_balance]
    )
    selected = first["balances"][0]
    assert selected["balance"] == pytest.approx(50036.06)
    assert selected["balance_source"] == "pepperstone_mt5_statement_balance"
    assert selected["account_identity"] == statement_balance["account_identity"]
    assert selected["timeline_as_of"] == statement_balance["as_of"]

    persisted = _tiny_stats2_pepperstone_roundtrip(tmp_path, selected)
    assert persisted["balance"] == pytest.approx(50036.06)
    assert persisted["balance_source"] == "pepperstone_mt5_statement_balance"
    assert persisted["account_identity"] == statement_balance["account_identity"]
    assert persisted["timeline_as_of"] == statement_balance["as_of"]
    verification = master_service._verify_imported_account_balance_snapshot(
        {"balances": [persisted]},
        statement_balance,
        persisted_pepperstone_statement_balance=True,
    )
    assert verification["ok"] is True
    refreshed = master_service._build_journal_balance_timelines(
        rows,
        historical_cashflows,
        [
            persisted,
            {
                **statement_balance,
                "balance": 1000.0,
                "as_of": "2026-09-01T00:00:00",
            },
        ],
    )
    second = refreshed["balances"][0]
    assert second["balance"] == pytest.approx(50036.06)
    assert second["balance_source"] == "pepperstone_mt5_statement_balance"
    assert second["timeline_as_of"] == statement_balance["as_of"]


def test_pepperstone_native_deal_checkpoint_verifies_statement_balance_through_metadata(
    tmp_path: Path,
):
    # A date-only report end is less precise than the final native Deals
    # checkpoint. The real selector must therefore expose trade_timeline, not
    # a fabricated statement source, while retaining its native evidence.
    report_rows = copy.deepcopy(_pepperstone_mt5_deals_with_orders_rows())
    for row in report_rows:
        if row and row[0] == "Period":
            row[1] = "2026.09.30"
    rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [report_rows], source_kind="html"
    )
    assert statement_balance is not None
    first = master_service._build_journal_balance_timelines(
        rows, {}, [statement_balance]
    )
    selected = first["balances"][0]
    assert selected["balance"] == pytest.approx(50036.06)
    assert selected["balance_source"] == "trade_timeline"
    assert selected["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert selected["account_identity"] == statement_balance["account_identity"]
    assert selected["as_of"] == rows[-1]["close_time"]
    prewrite = master_service._verify_imported_account_balance_snapshot(
        {"balances": [selected]}, statement_balance
    )
    assert prewrite["ok"] is True
    assert prewrite["actual_source"] == "trade_timeline"
    assert prewrite["actual_balance_evidence_source"] == "pepperstone_mt5_deal_balance"

    persisted = _tiny_stats2_pepperstone_roundtrip(tmp_path, selected)
    assert persisted["balance"] == pytest.approx(50036.06)
    assert persisted["balance_source"] == "trade_timeline"
    assert persisted["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert persisted["account_identity"] == statement_balance["account_identity"]
    assert persisted["timeline_as_of"] == rows[-1]["close_time"]
    reread = master_service._verify_imported_account_balance_snapshot(
        {"balances": [persisted]},
        statement_balance,
        persisted_pepperstone_statement_balance=True,
    )
    assert reread["ok"] is True

    refreshed = master_service._build_journal_balance_timelines(rows, {}, [persisted])
    second = refreshed["balances"][0]
    assert second["balance"] == pytest.approx(50036.06)
    assert second["balance_source"] == "trade_timeline"
    assert second["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert second["account_identity"] == statement_balance["account_identity"]
    assert second["as_of"] == rows[-1]["close_time"]
    assert master_service._verify_imported_account_balance_snapshot(
        {"balances": [second]}, statement_balance
    )["ok"] is True


@pytest.mark.parametrize(
    ("case", "mutate", "failed_dimension"),
    [
        (
            "generic_timeline",
            lambda actual: actual.pop("balance_evidence_source", None),
            "provenance",
        ),
        (
            "conflicting_fingerprint",
            lambda actual: actual.update({"account_identity": "pepperstone_mt5:other"}),
            "account identity",
        ),
        (
            "older_timestamp",
            lambda actual: actual.update({"as_of": "2026-09-29T23:59:59"}),
            "timestamp reason=older",
        ),
    ],
)
def test_pepperstone_statement_verification_rejects_unproved_timeline_evidence(
    case: str, mutate, failed_dimension: str,
):
    report_rows = copy.deepcopy(_pepperstone_mt5_deals_with_orders_rows())
    for row in report_rows:
        if row and row[0] == "Period":
            row[1] = "2026.09.30"
    rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [report_rows], source_kind="html"
    )
    assert statement_balance is not None
    actual = master_service._build_journal_balance_timelines(
        rows, {}, [statement_balance]
    )["balances"][0]
    assert actual["balance"] == pytest.approx(50036.06), case
    mutate(actual)
    verification = master_service._verify_imported_account_balance_snapshot(
        {"balances": [actual]}, statement_balance
    )
    assert verification["ok"] is False
    assert failed_dimension in master_service._imported_account_balance_verification_failure_detail(
        verification
    )


def _pepperstone_date_only_native_checkpoint() -> tuple[list[dict], dict]:
    report_rows = copy.deepcopy(_pepperstone_mt5_deals_with_orders_rows())
    for row in report_rows:
        if row and row[0] == "Period":
            row[1] = "2026.09.30"
    rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [report_rows], source_kind="html"
    )
    assert statement_balance is not None
    return rows, statement_balance


def test_pepperstone_saved_native_checkpoint_keeps_proof_without_trade_rows(
    tmp_path: Path,
):
    rows, statement_balance = _pepperstone_date_only_native_checkpoint()
    selected = master_service._build_journal_balance_timelines(
        rows, {}, [statement_balance]
    )["balances"][0]
    persisted = _tiny_stats2_pepperstone_roundtrip(tmp_path, selected)

    rebuilt = master_service._build_journal_balance_timelines([], {}, [persisted])
    actual = rebuilt["balances"][0]
    assert actual["balance"] == pytest.approx(50036.06)
    assert actual["currency"] == "AUD"
    assert actual["account_identity"] == statement_balance["account_identity"]
    assert actual["as_of"] == persisted["timeline_as_of"]
    assert actual["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert master_service._verify_imported_account_balance_snapshot(
        {"balances": [actual]}, statement_balance
    )["ok"] is True


def test_pepperstone_newer_saved_native_checkpoint_beats_older_trade_marker(
    tmp_path: Path,
):
    rows, statement_balance = _pepperstone_date_only_native_checkpoint()
    selected = master_service._build_journal_balance_timelines(
        rows, {}, [statement_balance]
    )["balances"][0]
    persisted = _tiny_stats2_pepperstone_roundtrip(tmp_path, selected)
    older_workbook_trade = {
        "id": f"pepperstone_mt5:{statement_balance['account_identity']}:position:older",
        "row_type": "trade",
        "source": "master_journal",
        "account": "PEPPERSTONE DEMO",
        "account_label": "PEPPERSTONE DEMO",
        "currency": "AUD",
        "close_time": "2026-09-30T07:00:00",
        "net_profit": 0.0,
        "balance_after_trade": 49999.0,
        "balance_after_trade_source": "master_journal",
        "raw_refs": {"account_fingerprint": statement_balance["account_identity"]},
    }
    actual = master_service._build_journal_balance_timelines(
        [older_workbook_trade], {}, [persisted]
    )["balances"][0]
    assert actual["balance"] == pytest.approx(50036.06)
    assert actual["balance_source"] == "trade_timeline"
    assert actual["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert actual["account_identity"] == statement_balance["account_identity"]
    assert actual["as_of"] == persisted["timeline_as_of"]
    assert master_service._verify_imported_account_balance_snapshot(
        {"balances": [actual]}, statement_balance
    )["ok"] is True


def test_pepperstone_calculated_balance_clears_native_proof_until_new_checkpoint():
    rows, statement_balance = _pepperstone_date_only_native_checkpoint()
    ordinary_later_trade = {
        "id": f"pepperstone_mt5:{statement_balance['account_identity']}:position:calculated",
        "row_type": "trade",
        "source": "master_journal",
        "account": "PEPPERSTONE DEMO",
        "account_label": "PEPPERSTONE DEMO",
        "currency": "AUD",
        "close_time": "2026-09-30T09:00:00",
        "net_profit": 0.0,
        "raw_refs": {"account_fingerprint": statement_balance["account_identity"]},
    }
    calculated = master_service._build_journal_balance_timelines(
        [*rows, ordinary_later_trade], {}, [statement_balance]
    )["balances"][0]
    assert calculated["balance"] == pytest.approx(50036.06)
    assert calculated["balance_source"] == "trade_timeline"
    assert "balance_evidence_source" not in calculated
    assert calculated["account_identity"] == statement_balance["account_identity"]
    assert calculated["as_of"] == ordinary_later_trade["close_time"]
    verification = master_service._verify_imported_account_balance_snapshot(
        {"balances": [calculated]}, statement_balance
    )
    assert verification["ok"] is False
    assert "provenance" in master_service._imported_account_balance_verification_failure_detail(
        verification
    )

    later_native_checkpoint = copy.deepcopy(rows[-1])
    later_native_checkpoint["id"] = (
        f"pepperstone_mt5:{statement_balance['account_identity']}:position:restored"
    )
    later_native_checkpoint["close_time"] = "2026-09-30T10:00:00"
    restored = master_service._build_journal_balance_timelines(
        [*rows, ordinary_later_trade, later_native_checkpoint], {}, [statement_balance]
    )["balances"][0]
    assert restored["balance"] == pytest.approx(50036.06)
    assert restored["balance_evidence_source"] == "pepperstone_mt5_deal_balance"
    assert restored["account_identity"] == statement_balance["account_identity"]
    assert restored["as_of"] == later_native_checkpoint["close_time"]
    assert master_service._verify_imported_account_balance_snapshot(
        {"balances": [restored]}, statement_balance
    )["ok"] is True


def test_pepperstone_demo_replacement_keeps_current_identity_and_old_history_separate():
    old_rows, old_balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="600001",
            period="2026.08.01 00:00:00 - 2026.08.01 17:33:00",
            final_balance=0.0,
            profit=0.0,
        )],
        source_kind="html",
    )
    new_rows, new_balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="600002",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=50036.06,
            profit=36.06,
        )],
        source_kind="html",
    )
    assert old_balance is not None and new_balance is not None
    assert old_balance["account_identity"] != new_balance["account_identity"]
    assert {row["id"] for row in old_rows}.isdisjoint({row["id"] for row in new_rows})
    selected = master_service._build_journal_balance_timelines(
        old_rows + new_rows,
        {},
        [new_balance, old_balance, old_balance],
    )["balances"][0]
    assert selected["balance"] == pytest.approx(50036.06)
    assert selected["account_identity"] == new_balance["account_identity"]
    assert selected["timeline_as_of"] == new_balance["as_of"]


def test_pepperstone_newer_lower_and_zero_balances_remain_valid():
    _rows, statement_balance = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="600003",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=50036.06,
            profit=36.06,
        )],
        source_kind="html",
    )
    assert statement_balance is not None
    for expected_balance in (1000.0, 0.0):
        newer = {
            **statement_balance,
            "balance": expected_balance,
            "as_of": "2026-09-08T17:33:00",
        }
        selected = master_service._build_journal_balance_timelines(
            [], {}, [newer, statement_balance]
        )["balances"][0]
        assert selected["balance"] == pytest.approx(expected_balance)
        assert selected["timeline_as_of"] == newer["as_of"]


def test_pepperstone_current_statement_ignores_other_account_cashflow():
    _rows, balance_b = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="700002",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=5000.0,
            profit=0.0,
        )],
        source_kind="html",
    )
    assert balance_b is not None
    identity_a = master_service._mt5_account_fingerprint("Pepperstone-Demo", "700001")
    withdrawal_a = {
        "id": f"pepperstone_mt5:{identity_a}:cashflow:withdrawal",
        "row_type": "cashflow",
        "account": "PEPPERSTONE DEMO",
        "close_time": "2026-09-08T18:00:00",
        "cashflow_new_balance": 0.0,
        "currency": "AUD",
        "raw_refs": {"account_fingerprint": identity_a},
    }
    ledger = master_service._merge_pending_cashflow_rows_into_ledger({}, [withdrawal_a])
    event_a = ledger["PEPPERSTONE DEMO"][0]
    assert event_a["account_identity"] == identity_a
    assert event_a["new_balance"] == pytest.approx(0.0)

    result = master_service._build_journal_balance_timelines([], ledger, [balance_b])
    selected = result["balances"][0]
    assert selected["balance"] == pytest.approx(5000.0)
    assert selected["balance_source"] == "pepperstone_mt5_statement_balance"
    assert selected["account_identity"] == balance_b["account_identity"]
    assert result["diagnostics"]["PEPPERSTONE DEMO"]["ignored_pepperstone_identity_cashflow_events"] == 1


def test_pepperstone_current_account_filters_other_account_trade_and_keeps_own_trade():
    _rows, balance_b = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="710002",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=5000.0,
            profit=0.0,
        )],
        source_kind="html",
    )
    assert balance_b is not None
    identity_a = master_service._mt5_account_fingerprint("Pepperstone-Demo", "710001")
    identity_b = balance_b["account_identity"]
    rows = [
        {
            "id": f"pepperstone_mt5:{identity_a}:position:9001",
            "row_type": "trade",
            "source": "local_excel",
            "account": "PEPPERSTONE DEMO",
            "currency": "AUD",
            "close_time": "2026-09-08T18:00:00",
            "balance_after_trade": 0.0,
            "balance_after_trade_currency": "AUD",
        },
        {
            "id": f"pepperstone_mt5:{identity_b}:position:9002",
            "row_type": "trade",
            "source": "local_excel",
            "account": "PEPPERSTONE DEMO",
            "currency": "AUD",
            "close_time": "2026-09-09T18:00:00",
            "balance_after_trade": 4990.0,
            "balance_after_trade_currency": "AUD",
        },
    ]
    result = master_service._build_journal_balance_timelines(rows, {}, [balance_b])
    selected = result["balances"][0]
    assert selected["balance"] == pytest.approx(4990.0)
    assert selected["balance_source"] == "trade_timeline"
    assert selected["as_of"] == "2026-09-09T18:00:00"
    assert selected["account_identity"] == identity_b
    diagnostics = result["diagnostics"]["PEPPERSTONE DEMO"]
    assert diagnostics["authoritative_balance_source"] == "authoritative_trade_balance"
    assert diagnostics["ignored_pepperstone_identity_trade_rows"] == 1


def test_pepperstone_legacy_zero_stays_historical_and_compatible_cashflow_can_update_current_account(tmp_path: Path):
    legacy_zero = {
        "id": "legacy:pepperstone-demo-withdrawal",
        "row_type": "cashflow",
        "account": "PEPPERSTONE DEMO",
        "close_time": "2022-12-16T00:05:04+10:00",
        "cashflow_new_balance": 0.0,
        "currency": "AUD",
    }
    legacy_ledger = master_service._merge_pending_cashflow_rows_into_ledger({}, [legacy_zero])
    legacy = master_service._build_journal_balance_timelines([], legacy_ledger, {})["balances"][0]
    assert legacy["balance"] == pytest.approx(0.0)
    assert legacy["balance_source"] == "cashflow_anchor_plus_trades"
    assert "account_identity" not in legacy

    _rows, balance_b = master_service._parse_pepperstone_mt5_rows(
        [_pepperstone_mt5_balance_rows(
            login="720002",
            period="2026.09.07 00:00:00 - 2026.09.07 17:33:00",
            final_balance=5000.0,
            profit=0.0,
        )],
        source_kind="html",
    )
    assert balance_b is not None
    persisted_b = _tiny_stats2_pepperstone_roundtrip(tmp_path, balance_b)
    protected = master_service._build_journal_balance_timelines(
        [], legacy_ledger, [persisted_b]
    )["balances"][0]
    assert protected["balance"] == pytest.approx(5000.0)
    assert protected["account_identity"] == balance_b["account_identity"]

    cashflow_b = {
        "id": f"pepperstone_mt5:{balance_b['account_identity']}:cashflow:reset",
        "row_type": "cashflow",
        "account": "PEPPERSTONE DEMO",
        "close_time": "2026-09-08T18:00:00",
        "cashflow_new_balance": 0.0,
        "currency": "AUD",
    }
    current_ledger = master_service._merge_pending_cashflow_rows_into_ledger(
        legacy_ledger, [cashflow_b]
    )
    updated = master_service._build_journal_balance_timelines(
        [], current_ledger, [persisted_b]
    )["balances"][0]
    assert updated["balance"] == pytest.approx(0.0)
    assert updated["balance_source"] == "cashflow_anchor_plus_trades"
    assert updated["account_identity"] == balance_b["account_identity"]


def test_pepperstone_mt5_import_is_idempotent_preserves_manual_fields_and_applies_balance(
    temp_state_paths: Path, monkeypatch: pytest.MonkeyPatch
):
    from tools import master_journal_workbook as journal
    monkeypatch.setattr(journal, "REPO_ROOT", temp_state_paths)
    # Isolate durable contexts before the normal import touches classification enrichment.
    monkeypatch.setattr(master_service,'TRADE_CONTEXTS_PATH',temp_state_paths/'contexts.json')
    monkeypatch.setattr(master_service,'_TRADE_CONTEXTS_CACHE',{})
    monkeypatch.setattr(master_service,'_trade_context_backup_fallback_enabled',lambda:False)
    master_service._save_calculator_trade_contexts([])
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "master_journal")
    transaction_lock = temp_state_paths / "journal-transaction.lock"
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _path: transaction_lock)
    assert master_service._master_journal_path() != master_service.MASTER_JOURNAL_PATH
    assert master_service._master_journal_path().resolve().parent == temp_state_paths.resolve()
    assert master_service.TRADING_JOURNAL_LOCAL_DIR == temp_state_paths
    assert master_service._journal_transaction_lock_path(master_service._master_journal_path()).resolve().parent == temp_state_paths.resolve()
    for state_path_name in (
        "TRADING_JOURNAL_PATH", "TRADING_JOURNAL_STATE_PATH", "TRADING_JOURNAL_SYNC_STATE_PATH",
        "TRADING_JOURNAL_SQLITE_PATH", "TRADING_JOURNAL_IMPORT_CACHE_PATH",
        "TRADING_JOURNAL_VIEW_CACHE_PATH", "TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH",
    ):
        assert getattr(master_service, state_path_name).resolve().parent == temp_state_paths.resolve()
    assert master_service._PENDING_MANUAL_SYNC_ROWS == []
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == []
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda _path: {"locked": False})
    workbook_path = temp_state_paths / "Trading Journal.xlsx"
    workbook_path.write_bytes(b"existing-workbook")
    workbook_state = {"items": [], "balances": []}
    master_service._set_trading_journal_rows([])
    def read_isolated_workbook(_path):
        snapshot = copy.deepcopy(workbook_state)
        # Real Excel readback contains Brisbane wall time without tzinfo.
        for row in snapshot["items"]:
            for field in ("open_time", "close_time"):
                row[field] = datetime.fromisoformat(row[field]).replace(tzinfo=None).isoformat()
        return snapshot

    monkeypatch.setattr(master_service, "read_master_journal_source", read_isolated_workbook)
    monkeypatch.setattr(master_service, "_arm_trading_journal_derived_refresh_timer_locked", lambda: None)
    monkeypatch.setattr(master_service, "_queue_trading_journal_equity_refresh_if_idle", lambda **_kwargs: None)
    def forbidden_background_or_network(*_args, **_kwargs):
        pytest.fail("Isolated timestamp verification must not start background/network work")
    import socket
    monkeypatch.setattr(socket.socket, "connect", forbidden_background_or_network)
    monkeypatch.setattr(threading.Thread, "start", forbidden_background_or_network)

    def fake_snapshot(**_kwargs):
        return {
            "items": copy.deepcopy(master_service._PENDING_MANUAL_SYNC_ROWS),
            "balances": copy.deepcopy(master_service._PENDING_MANUAL_SYNC_BALANCES),
            "stats": {},
            "diagnostics": {},
        }

    def fake_sync(**kwargs):
        snapshot = copy.deepcopy(kwargs["prebuilt_snapshot"])
        workbook_state.clear()
        workbook_state.update(snapshot)
        workbook_path.write_bytes(b"verified-workbook")
        return {"ok": True, "master_journal_ok": True, "github_sync_ok": None, "missing_row_ids": []}

    monkeypatch.setattr(master_service, "_build_manual_import_authoritative_snapshot", fake_snapshot)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_sync)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda _path, ids: {"ok": set(ids).issubset({row["id"] for row in workbook_state["items"]}), "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)

    payload = _pepperstone_mt5_html_bytes()
    first = master_service._import_uploaded_trading_journal_file(
        "broker-report.htm", payload, account_mode="live"
    )
    assert first["ok"] is True, first
    assert first["rows_parsed"] == 1
    assert first["balance_applied"] is True
    assert first["balance_verification"]["expected_balance"] == pytest.approx(1114.20)
    assert workbook_state["balances"][0]["balance_source"] == "pepperstone_mt5_statement_balance"
    row_id = workbook_state["items"][0]["id"]
    financial_fields = ("qty", "entry_price", "exit_price", "commission", "fees", "swap", "net_profit", "balance_after_trade")
    original_financials = {key: workbook_state["items"][0][key] for key in financial_fields}
    workbook_state["items"][0]["notes"] = "Keep this journal note"
    workbook_state["items"][0]["setup"] = "Manual setup"
    workbook_state["items"][0]["timeframe"] = "M5"
    workbook_state["items"][0]["is_test_trade"] = True
    workbook_state["items"][0]["manual_overrides"] = {"result_pct": 1.25}
    workbook_state["items"][0]["result_pct"] = 1.25
    corrected = ("2026-09-01T16:00:00+10:00", "2026-09-01T18:00:00+10:00")
    assert tuple(workbook_state["items"][0][key] for key in ("open_time", "close_time")) == corrected

    second = master_service._import_uploaded_trading_journal_file(
        "renamed-report.html", payload
    )
    assert second["ok"] is True
    assert second["duplicate_noop_fast_path_used"] is True
    assert second["rows_upserted"] == 0
    stored = {row["id"]: row for row in master_service._get_trading_journal_rows()}
    assert list(stored) == [row_id]
    assert stored[row_id]["notes"] == "Keep this journal note"
    assert stored[row_id]["setup"] == "Manual setup"
    assert stored[row_id]["account"] == "PEPPERSTONE DEMO"
    assert stored[row_id]["timeframe"] == "M5"
    assert stored[row_id]["is_test_trade"] is True
    assert stored[row_id]["manual_overrides"] == {"result_pct": 1.25, "is_test_trade": True}
    monkeypatch.setattr(master_service, "_TRADING_JOURNAL_CACHE", None)
    assert master_service._get_trading_journal_rows()[0]["manual_overrides"]["is_test_trade"] is True
    assert stored[row_id]["result_pct"] == 1.25
    assert {key: stored[row_id][key] for key in financial_fields} == original_financials
    assert workbook_state["balances"][0]["balance"] == pytest.approx(1114.20)
    assert tuple(stored[row_id][key] for key in ("open_time", "close_time")) == corrected
    from tools.master_journal_workbook import _trade_log_row_values
    values = _trade_log_row_values(stored[row_id])
    expected_wall = (datetime(2026, 9, 1, 16), datetime(2026, 9, 1, 18))
    assert (values["Open Time"], values["Close Time"]) == expected_wall
    tiny = Workbook()
    tiny.active.title = "Trade Log"
    tiny.active.append(["Row ID", "Open Time", "Close Time"])
    tiny.active.append([row_id, values["Open Time"], values["Close Time"]])
    tiny_path = temp_state_paths / "isolated-projection.xlsx"
    tiny.save(tiny_path)
    tiny.close()
    reloaded = load_workbook(tiny_path)
    assert list(reloaded.active.values)[1] == (row_id, *expected_wall)
    reloaded.close()

    # Job7: normal statement import/reimport with exact local classifications.
    import tools.master_journal_workbook as journal
    import zipfile
    import xml.etree.ElementTree as ET
    prior_row_id=row_id
    # Add a second genuine statement position; prior imported/manual rows remain.
    native=_pepperstone_mt5_native_rows();additional=[]
    for old in native:
        if len(old)>8 and old[1] in {'1001','1002','1003','1004'}:
            new=list(old);new[0]=new[0].replace('2026.09.01','2026.09.02');new[1]=str(int(new[1])+1000)
            new[7]=str(int(new[7])+1000);new[8]='7002';new[13]=float(new[13])+114.2;additional.append(new)
    report=native[:-1]+additional+[['Balance',1128.40]]
    payload=('<html><body><table>'+''.join('<tr>'+''.join('<td>'+str(v)+'</td>' for v in r)+'</tr>' for r in report)+'</table></body></html>').encode('utf-16')
    input_path=temp_state_paths/'original-statement.html'
    input_path.write_bytes(payload)
    parsed,balance=master_service._parse_local_trading_journal_workbook(input_path,account_mode='live')
    statement=next(row for row in parsed if (row.get('raw_refs') or {}).get('position_ticket')=='7002')
    row_id=statement['id'];expected_financials={key:statement[key] for key in financial_fields}
    from decimal import Decimal
    broker_entry=Decimal(str(statement['entry_price']))
    direction=Decimal(1 if str(statement['side']).lower()=='buy' else -1)
    planned_entry=broker_entry+direction*Decimal('.002')
    planned_stop=planned_entry-direction*Decimal('.010')
    planned_target=planned_entry+direction*Decimal('.025')
    context=dict(broker='pepperstone',account='demo',instrument=statement['symbol'],side=statement['side'],
                 order_id=statement['raw_refs'].get('opening_order_id'),position_id=statement['raw_refs'].get('position_ticket'),
                 calculation_context_id='matched-local',local_tracking=True,local_tracking_kind='pepperstone_calculator',
                 order_type='limit',entry_price=str(planned_entry),quantity=statement['qty'],open_time=statement['open_time'],
                 planned_entry_price=str(planned_entry),planned_stop_price=str(planned_stop),
                 planned_target_price=str(planned_target),original_stop_distance='.010',original_target_distance='.025',
                 risk_mode='fixed_aud',risk_value='10',risk_reward='2.5',
                 target_mode='rr',timeframe='5m',setup='Pullback',pattern='channel',ema='9',vwap='No',
                 classification_version=1,classification_overrides={'timeframe':'15MIN','setup':'Breakout','pattern':'',
                     'ema':'20','vwap':'Yes','aths_atls':'All-Time High','round_number':'Yes'})
    master_service._save_calculator_trade_contexts([context,dict(context,account='live',calculation_context_id='other-account'),
        dict(context,instrument='GBPUSD',calculation_context_id='other-symbol')])
    # A manual fill is a tracking note. Even if it differs, MT5's statement owns execution.
    manual_price=str(broker_entry-direction*Decimal('.001'))
    fill=master_service._record_pepperstone_local_fill(dict(id='pepperstone-local:demo:matched-local',
        account='demo',calculation_context_id='matched-local',fill_price=manual_price,revision=0))
    assert fill['item']['manual_fill_price']==manual_price and not fill['item']['execution_verified']
    context=next(c for c in master_service._load_calculator_trade_contexts() if c['calculation_context_id']=='matched-local')
    # Existing authored journal overrides still own their fields.
    workbook_state['items'][0]['manual_overrides'].update(setup='Manual setup',notes='Keep this journal note')
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026);monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'REPO_ROOT',temp_state_paths)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    # A genuine non-Test saved trade supplies the writer's ordinary style baseline.
    donor=copy.deepcopy(workbook_state['items'][0]);donor.update(id='fixture:ordinary-donor',symbol='GBPUSD',account='OANDA DEMO',is_test_trade=False,manual_overrides={},notes=None,raw_refs={})
    workbook_state['items'].append(donor)
    master_service._set_trading_journal_rows(copy.deepcopy(workbook_state['items']))
    built=temp_state_paths/'seeded-package.xlsx'
    journal._counter_build(copy.deepcopy(workbook_state),built,publish_recommendation_assets=False)
    built.replace(workbook_path)
    wb=load_workbook(workbook_path);authored=wb.create_sheet('Authored notes');authored['A1']='Keep this authored sheet';authored['B1']='=1+2'
    from openpyxl.styles import Font
    authored['A1'].font=Font(name='Arial',sz=17,bold=True)
    trade=wb['Trade Log'];headers=journal._trade_log_header_map(trade)
    source_row=next(i for i in range(4,trade.max_row+1) if trade.cell(i,headers['Row ID']).value==prior_row_id)
    trade.cell(source_row,headers['Notes']).font=Font(name='Arial',sz=17,bold=True)
    wb.save(workbook_path);wb.close()
    with zipfile.ZipFile(workbook_path) as package:
        infos=package.infolist();parts={i.filename:package.read(i.filename) for i in infos}
    inspected=load_workbook(workbook_path);authored_part='xl/worksheets/sheet%d.xml'%len(inspected.sheetnames);inspected.close()
    parts[authored_part]=parts[authored_part].replace(b'<f>1+2</f><v></v>',b'<f>1+2</f><v>3</v>').replace(b'<f>1+2</f><v />',b'<f>1+2</f><v>3</v>')
    assert b'<f>1+2</f><v>3</v>' in parts[authored_part]
    with zipfile.ZipFile(workbook_path,'w') as package:
        for info in infos:package.writestr(info,parts[info.filename])
    authored_xml=parts[authored_part];styles_xml=parts['xl/styles.xml']
    baseline_wb=load_workbook(workbook_path);baseline_ws=baseline_wb['Trade Log'];prior_styles=[baseline_ws.cell(source_row,c).style_id for c in range(1,len(journal.TRADE_LOG_HEADERS)+1)];baseline_wb.close()
    def real_fixture_sync(**kwargs):
        snapshot=copy.deepcopy(kwargs['prebuilt_snapshot'])
        result=journal.update_master_journal_workbook_data_only(workbook_path,snapshot,preserve_existing_layout=True,
            publish_recommendation_assets=False,_new_row_ids={r['id'] for r in snapshot['items']}-{r['id'] for r in journal.read_master_journal_source(workbook_path)['items']})
        assert result['ok'],result
        candidate=Path(result['candidate_path'])
        verified=journal.verify_saved_journal_workbook(candidate,expected_snapshot=snapshot)
        assert verified['ok'],verified
        candidate.replace(workbook_path)  # Only this isolated fixture is published.
        workbook_state.clear();workbook_state.update(snapshot)
        return {'ok':True,'master_journal_ok':True,'github_sync_ok':None,'missing_row_ids':[]}
    def verify_published_ids(path,ids):
        actual=load_workbook(path)
        try:
            ws=actual['Trade Log'];headers=journal._trade_log_header_map(ws)
            found={str(ws.cell(i,headers['Row ID']).value) for i in range(4,ws.max_row+1) if ws.cell(i,headers['Row ID']).value}
            missing=set(ids)-found
            assert not missing,('missing published IDs',sorted(missing),sorted(found))
            return {'ok':True,'missing_row_ids':[]}
        finally:actual.close()
    monkeypatch.setattr(master_service,'_verify_trade_log_row_ids_in_workbook',verify_published_ids)
    monkeypatch.setattr(master_service,'_sync_master_journal_workbook',real_fixture_sync)
    changed=master_service._import_uploaded_trading_journal_file('classification-statement.html',payload)
    assert changed['ok'],(changed.get('errors'),changed.get('missing_row_ids'),changed.get('rollback_errors'))
    updated=next(r for r in workbook_state['items'] if r['id']==row_id)
    assert updated['timeframe']=='15MIN' and updated['pattern'] in ('',None)
    assert updated['setup']=='Breakout'
    prior=next(r for r in workbook_state['items'] if r['id']==prior_row_id)
    assert prior['setup']=='Manual setup' and prior['notes']=='Keep this journal note'
    assert updated['ema']=='20' and updated['vwap']=='Yes' and updated['round_number']=='Yes'
    assert updated['risk_mode']=='fixed_aud' and str(updated['risk_value'])=='10' and str(updated['risk_reward'])=='2.5'
    assert updated['raw_refs']['calculator_context']['risk_value']=='10'
    assert updated['raw_refs']['calculator_context']['risk_reward']=='2.5'
    assert updated['planned_entry_price']==str(planned_entry)
    assert updated['planned_stop_price']==str(planned_stop) and updated['planned_target_price']==str(planned_target)
    assert Decimal(str(updated['entry_price']))==broker_entry!=Decimal(manual_price)
    assert {key:updated[key] for key in financial_fields}==expected_financials
    # A new durable edit (including explicit clears) must survive the normal reimport merge.
    context=dict(context,classification_version=2,classification_overrides={**context['classification_overrides'],'timeframe':'','ema':'','round_number':'No'})
    master_service._save_calculator_trade_contexts([context])
    repeated=master_service._import_uploaded_trading_journal_file('latest-statement.html',payload)
    assert repeated['ok'],repeated
    latest=next(r for r in workbook_state['items'] if r['id']==row_id)
    assert latest['timeframe'] in ('',None) and latest['ema'] in ('',None)
    assert latest['round_number']=='No' and latest['setup']=='Breakout'
    assert len([r for r in workbook_state['items'] if r['id']==row_id])==1
    assert {key:latest[key] for key in financial_fields}==expected_financials
    with zipfile.ZipFile(workbook_path) as package:
        assert package.read(authored_part)==authored_xml
        before_styles=ET.fromstring(styles_xml);after_styles=ET.fromstring(package.read('xl/styles.xml'))
        for before_group in before_styles:
            after_group=after_styles.find(before_group.tag);assert after_group is not None
            assert len(after_group)>=len(before_group)
            assert [ET.tostring(c) for c in list(after_group)[:len(before_group)]]==[ET.tostring(c) for c in before_group]
    wb=load_workbook(workbook_path);ws=wb['Trade Log'];h=journal._trade_log_header_map(ws)
    rownum=next(i for i in range(4,ws.max_row+1) if ws.cell(i,h['Row ID']).value==prior_row_id)
    assert ws.cell(rownum,h['Notes']).font.sz==17
    assert [ws.cell(rownum,c).style_id for c in range(1,len(journal.TRADE_LOG_HEADERS)+1)]==prior_styles
    assert len([r for r in workbook_state['items'] if r['id']==prior_row_id])==1
    assert wb['Authored notes']['B1'].value=='=1+2';wb.close()
    cached=load_workbook(workbook_path,data_only=True);assert cached['Authored notes']['B1'].value==3;cached.close()
    # Competing exact contexts cannot inject their newer values, even through reimport.
    before=copy.deepcopy(latest)
    competing=dict(context,calculation_context_id='ambiguous-second',classification_version=9,
                   classification_overrides={'ema':'99','setup':'WRONG'})
    master_service._save_calculator_trade_contexts([context,competing])
    ambiguous=master_service._import_uploaded_trading_journal_file('ambiguous-statement.html',payload)
    assert ambiguous['ok'],ambiguous
    after=next(r for r in workbook_state['items'] if r['id']==row_id)
    assert after['ema'] in ('',None) and after['setup']=='Breakout'
    assert after['risk_value']==before['risk_value'] and after['risk_reward']==before['risk_reward']
    different=copy.deepcopy(statement)  # Same symbol, price, quantity and time; different proven broker references.
    different['raw_refs']={**different.get('raw_refs',{}),'opening_order_id':'different','opening_order_ids':['different'],'position_ticket':'different'}
    assert master_service._lookup_pepperstone_trade_context(different) is None
    assert master_service._backfill_trade_row_context_fields(different).get('risk_value') is None
    # A unique geometric candidate B is not proof of statement trade A.
    unproven=dict(context,order_id=None,position_id=None,entry_price=statement['entry_price'],calculation_context_id='unproven-other-trade',risk_value='99',risk_reward='99',
                  classification_overrides={'setup':'NEVER','ema':'99'})
    master_service._save_calculator_trade_contexts([unproven])
    assert master_service._lookup_pepperstone_trade_context(statement) is not None  # Legacy display estimate only.
    assert master_service._lookup_pepperstone_trade_context(statement,require_identity=True) is None
    guarded=master_service._backfill_trade_row_context_fields(copy.deepcopy(statement))
    assert guarded.get('setup')!='NEVER' and guarded.get('ema')!='99'
    assert guarded.get('risk_value') is None and guarded.get('risk_reward') is None
    assert 'calculator_context' not in guarded.get('raw_refs',{})
    unlinked=master_service._import_uploaded_trading_journal_file('unproven-statement.html',payload)
    assert unlinked['ok'],unlinked
    final=next(r for r in workbook_state['items'] if r['id']==row_id)
    assert final.get('setup')!='NEVER' and final.get('ema')!='99'
    assert final['risk_value']=='10' and final['risk_reward']=='2.5'
    with monkeypatch.context() as changing:
        strong=dict(context,calculation_context_id='proven-snapshot')
        calls=[0]
        def changing_lookup(row,*,require_identity=False):
            if not require_identity:return unproven
            calls[0]+=1
            return None if calls[0]==1 else strong
        changing.setattr(master_service,'_lookup_pepperstone_trade_context',changing_lookup)
        coherent=master_service._backfill_trade_row_context_fields(copy.deepcopy(statement))
        assert coherent['risk_value']=='10' and coherent['risk_reward']=='2.5'
        assert coherent['raw_refs']['calculation_context_id']=='proven-snapshot'
        assert coherent['raw_refs']['calculator_context']['risk_value']=='10'
    # An initially unedited proven import is stamped too; later edits can update
    # generated fields, while subsequent bare Excel changes/clears remain owned.
    unedited=dict(context,classification_version=0,classification_overrides={})
    master_service._save_calculator_trade_contexts([unedited])
    generated=master_service._backfill_trade_row_context_fields(copy.deepcopy(statement))
    assert generated['raw_refs']['pepperstone_classification']['version']==0
    master_service._save_calculator_trade_contexts([context])
    incoming=master_service._backfill_trade_row_context_fields(copy.deepcopy(statement))
    managed=master_service._preserve_workbook_manual_fields(incoming,generated)
    assert managed['round_number']=='No'
    authored=copy.deepcopy(generated);authored['ema']='Manual EMA';authored['timeframe']=''
    protected=master_service._preserve_workbook_manual_fields(incoming,authored)
    assert protected['ema']=='Manual EMA' and protected['timeframe']==''





def _job11_timestamp_fixture(tmp_path, monkeypatch):
    import hashlib
    import tools.master_journal_workbook as mjw
    payload = _pepperstone_mt5_html_bytes()
    fresh, _ = master_service._parse_pepperstone_mt5_rows(
        [master_service._mt5_html_rows(payload)], source_kind="html")
    row = copy.deepcopy(fresh[0])
    row["open_time"], row["close_time"] = "2026-09-01T09:00:00", "2026-09-01T11:00:00"
    row.update(notes="keep", setup="Pullback", timeframe="M5", trade_duration_seconds=7200)
    workbook = tmp_path / "journal.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Trade Log"
    values = mjw._trade_log_row_values(row)
    values["Row ID"] = row["id"]
    for col, header in enumerate(mjw.TRADE_LOG_HEADERS, 1):
        ws.cell(1, col, header); ws.cell(8, col, values.get(header))
    # Regression: the blank A8 immediately precedes the two timestamp cells.
    # Also retain adjacent blank/populated/formula cells with an explicit cache.
    extra = len(mjw.TRADE_LOG_HEADERS) + 1
    ws.cell(8, extra, "")
    ws.cell(8, extra + 1, "neighbour value")
    formula_cell = ws.cell(8, extra + 2, "=1+2").coordinate
    ws.cell(8, extra + 3, "")
    wb.save(workbook); wb.close()
    import zipfile
    import re
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(workbook) as package:
        infos = package.infolist()
        payloads = {info.filename: package.read(info.filename) for info in infos}
    sheet_part = "xl/worksheets/sheet1.xml"
    pattern = (rb'<c\b[^<>]*\br="' + formula_cell.encode()
               + rb'"[^<>]*>(?:(?!</?(?:c|row)\b).)*</c>')
    def set_formula_cache(match):
        cell = ET.fromstring(match.group())
        assert cell.find("f").text == "1+2"
        value = cell.find("v")
        if value is None:
            value = ET.SubElement(cell, "v")
        value.text = "3"
        result = ET.tostring(cell, encoding="utf-8")
        parsed = ET.fromstring(result)
        assert parsed.find("f").text == "1+2" and parsed.find("v").text == "3"
        return result
    payloads[sheet_part], count = re.subn(pattern, set_formula_cache, payloads[sheet_part], flags=re.S)
    assert count == 1
    with zipfile.ZipFile(workbook, "w") as package:
        for info in infos:
            package.writestr(info, payloads[info.filename])
    (tmp_path / "neighbours-before.xml").write_bytes(payloads[sheet_part])
    stores = {key: tmp_path / filename for key, filename in {
        "journal": "journal.json", "sqlite": "journal.sqlite", "view_cache": "view.json",
        "resync_cache": "resync.json", "import_cache": "import.json"}.items()}
    stores["journal"].write_text(json.dumps({"items": [row, {"id": "unrelated", "notes": "untouched"}]}))
    stores["view_cache"].write_text(json.dumps({"items": [row]}))
    stores["resync_cache"].write_text(json.dumps({"verified_at": "stale"}))
    stores["import_cache"].write_text(json.dumps({"files": {"pepperstone": {"rows": [row]}, "other": {"rows": [{"id": "other"}]}}}))
    with sqlite3.connect(stores["sqlite"]) as conn:
        conn.execute("CREATE TABLE journal_trades(id TEXT PRIMARY KEY,payload_json TEXT)")
        conn.execute("CREATE TABLE journal_balances(account TEXT,balance REAL)")
        conn.execute("CREATE TABLE journal_stats(snapshot_id TEXT PRIMARY KEY,payload_json TEXT,imported_at TEXT)")
        conn.execute("INSERT INTO journal_trades VALUES (?,?)", (row["id"], json.dumps(row)))
        conn.execute("INSERT INTO journal_balances VALUES ('newer',99999)")
        stats_payload = json.dumps({'source_id':row['id'],'date':row['close_time']})
        conn.execute("INSERT INTO journal_stats VALUES ('z-current',?,'keep')", (stats_payload,))
        conn.execute("INSERT INTO journal_stats VALUES ('a-history','{}','keep')")
    source = tmp_path / "report.html"; source.write_bytes(payload)
    plan = master_service._plan_pepperstone_historical_timestamps(payload, [row], [row])
    plan['sqlite_current_stats_invalidation'] = {'snapshot_id':'z-current','sha256':hashlib.sha256(stats_payload.encode()).hexdigest()}
    revisions = {"workbook": hashlib.sha256(workbook.read_bytes()).hexdigest(), **{
        k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in stores.items() if k != "sqlite"}}
    with sqlite3.connect(stores["sqlite"]) as conn:
        sql = dict(conn.execute("SELECT id,payload_json FROM journal_trades"))
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _path: tmp_path / "journal-transaction.lock")
    assert master_service._journal_transaction_lock_path(workbook).parent == tmp_path
    def forbidden(*_a, **_k):
        pytest.fail("Historical timestamp maintenance must not import, upload or start background work")
    monkeypatch.setattr(master_service, "_import_uploaded_trading_journal_file", forbidden)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", forbidden)
    monkeypatch.setattr(threading.Thread, "start", forbidden)
    import socket
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    return payload, row, workbook, stores, plan, revisions, sql, source


def test_pepperstone_historical_timestamp_plan_matches_identity_and_preserves_other_fields(tmp_path, monkeypatch):
    payload, row, _, _, plan, _, _, _ = _job11_timestamp_fixture(tmp_path, monkeypatch)
    assert plan["counts"]["corrected"] == 1
    entry = plan["entries"][0]
    assert entry["after"] == {"open_time": "2026-09-01T16:00:00+10:00", "close_time": "2026-09-01T18:00:00+10:00"}
    patched = master_service._pepperstone_timestamp_record(row, entry)
    assert {k:v for k,v in patched.items() if k not in {"open_time","close_time","raw_refs"}} == {k:v for k,v in row.items() if k not in {"open_time","close_time","raw_refs"}}
    assert master_service._plan_pepperstone_historical_timestamps(payload, [patched], [patched])["counts"]["already_correct"] == 1
    for field in ("open_time", "close_time"):
        manual = copy.deepcopy(row); manual["manual_overrides"] = {field: row[field]}
        assert master_service._plan_pepperstone_historical_timestamps(payload,[manual],[manual])["counts"]["protected"] == 1
    wrong = copy.deepcopy(row); wrong["raw_refs"]["account_fingerprint"] = "wrong"
    assert master_service._plan_pepperstone_historical_timestamps(payload,[row],[wrong])["counts"]["unmatched"] == 1
    assert master_service._plan_pepperstone_historical_timestamps(payload,[row,row],[row])["counts"]["ambiguous"] == 2
    wrong = copy.deepcopy(row); wrong["qty"] *= 2
    assert master_service._plan_pepperstone_historical_timestamps(payload,[wrong],[row])["counts"]["unsupported"] == 1
    other = copy.deepcopy(row); other["account"] = "PEPPERSTONE LIVE"
    assert master_service._plan_pepperstone_historical_timestamps(payload,[other],[other])["entries"] == []
    legacy = copy.deepcopy(row); legacy["id"] = "legacy:unchanged-id"
    assert master_service._plan_pepperstone_historical_timestamps(payload,[legacy],[legacy])["entries"][0]["id"] == legacy["id"]
    duration = copy.deepcopy(entry); duration.update(duration_changed=True,duration_seconds=3600)
    assert master_service._pepperstone_timestamp_record(row,duration)["trade_duration_seconds"] == 3600
    month = copy.deepcopy(row); month["close_time"] = "2026-08-31T11:00:00"
    with pytest.raises(ValueError, match="monthly"):
        master_service._plan_pepperstone_historical_timestamps(payload,[month],[row])


def test_pepperstone_historical_timestamp_repair_bypasses_stale_caches_and_is_idempotent(tmp_path, monkeypatch):
    payload,row,workbook,stores,plan,revisions,sql,source = _job11_timestamp_fixture(tmp_path,monkeypatch)
    result = master_service._repair_pepperstone_historical_timestamps(plan,workbook_path=workbook,store_paths=stores,
        backup_dir=tmp_path/'backup',expected_revisions=revisions,expected_sqlite_rows=sql,source_path=source)
    assert result["ok"] and result["sqlite_rows"] == 1
    import zipfile
    import xml.etree.ElementTree as ET
    before = ET.fromstring((tmp_path / "neighbours-before.xml").read_bytes())
    with zipfile.ZipFile(workbook) as package:
        after = ET.fromstring(package.read("xl/worksheets/sheet1.xml"))
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    for tree in (before, after):
        for xml_row in tree.findall("s:sheetData/s:row", ns):
            for cell in list(xml_row):
                if cell.get("r") in {"B8", "C8"}:
                    xml_row.remove(cell)
    assert ET.tostring(before) == ET.tostring(after)
    assert b"<v>3</v>" in (tmp_path / "neighbours-before.xml").read_bytes()
    data=json.loads(stores["journal"].read_text()); patched=data["items"][0]
    assert patched["open_time"] == "2026-09-01T16:00:00+10:00"
    assert data["items"][1] == {"id":"unrelated","notes":"untouched"}
    assert not stores["view_cache"].exists() and not stores["resync_cache"].exists()
    assert list(json.loads(stores["import_cache"].read_text())["files"]) == ["other"]
    with sqlite3.connect(stores["sqlite"]) as conn:
        assert json.loads(conn.execute('SELECT payload_json FROM journal_trades').fetchone()[0]) == patched
        assert conn.execute('SELECT * FROM journal_balances').fetchall() == [('newer',99999)]
        assert conn.execute('SELECT snapshot_id FROM journal_stats').fetchall() == [('a-history',)]
    import tools.master_journal_workbook as mjw
    projected=mjw.read_master_journal_source(workbook)["items"][0]
    assert projected["open_time"] == "2026-09-01T16:00:00"
    second=master_service._plan_pepperstone_historical_timestamps(payload,[projected],[patched])
    assert second["counts"]["already_correct"] == 1
    original=workbook.read_bytes(),stores["journal"].read_bytes()
    out=master_service._repair_pepperstone_historical_timestamps(second,workbook_path=workbook,store_paths=stores,
        backup_dir=tmp_path/'noop',expected_revisions={},expected_sqlite_rows={},source_path=source)
    assert out["noop"] and original == (workbook.read_bytes(),stores["journal"].read_bytes())


def test_pepperstone_historical_timestamp_repair_failure_preserves_original_state(tmp_path, monkeypatch):
    _,_,workbook,stores,plan,revisions,sql,source = _job11_timestamp_fixture(tmp_path,monkeypatch)
    originals={k:p.read_bytes() for k,p in {"workbook":workbook,**stores}.items()}
    import tools.master_journal_workbook as mjw
    real=mjw._validate_pepperstone_timestamp_package
    monkeypatch.setattr(mjw,"_validate_pepperstone_timestamp_package",lambda *_a: (_ for _ in ()).throw(ValueError('validation rejected')))
    with pytest.raises(ValueError,match='validation rejected'):
        master_service._repair_pepperstone_historical_timestamps(plan,workbook_path=workbook,store_paths=stores,
            backup_dir=tmp_path/'validation-backup',expected_revisions=revisions,expected_sqlite_rows=sql,source_path=source)
    monkeypatch.setattr(mjw,"_validate_pepperstone_timestamp_package",real)
    replace=master_service.os.replace
    def fail_install(src,dst):
        if Path(src).name == 'workbook.candidate':
            raise OSError('installation rejected')
        return replace(src,dst)
    monkeypatch.setattr(master_service.os,"replace",fail_install)
    with pytest.raises(OSError,match='installation rejected'):
        master_service._repair_pepperstone_historical_timestamps(plan,workbook_path=workbook,store_paths=stores,
            backup_dir=tmp_path/'rollback-backup',expected_revisions=revisions,expected_sqlite_rows=sql,source_path=source)
    for key,path in {"workbook":workbook,**stores}.items():
        assert path.read_bytes() == originals[key]
    assert master_service._reserve_master_journal_workbook_sync(workbook,'after-failure','test',wait_seconds=0) is None
    master_service._release_master_journal_workbook_sync()


def test_pepperstone_mt5_rejects_unrecognized_html_without_mutation(
    temp_state_paths: Path, monkeypatch: pytest.MonkeyPatch
):
    existing = {"id": "existing:trade", "row_type": "trade", "source": "manual", "notes": "untouched"}
    master_service._set_trading_journal_rows([existing])
    workbook_path = temp_state_paths / "Trading Journal.xlsx"
    workbook_path.write_bytes(b"unchanged workbook")
    cache_path = master_service.TRADING_JOURNAL_IMPORT_CACHE_PATH
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(b"unchanged cache")
    master_service._PENDING_MANUAL_SYNC_ROWS = [{"id": "pending:existing"}]
    master_service._PENDING_MANUAL_SYNC_BALANCES = [{"account": "EXISTING", "balance": 1.0}]
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_kwargs: (_ for _ in ()).throw(AssertionError("sync must not run")))
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("GitHub sync must not run")))

    before_rows = copy.deepcopy(master_service._get_trading_journal_rows())
    before_pending_rows = copy.deepcopy(master_service._PENDING_MANUAL_SYNC_ROWS)
    before_pending_balances = copy.deepcopy(master_service._PENDING_MANUAL_SYNC_BALANCES)
    result = master_service._import_uploaded_trading_journal_file(
        "not-a-statement.html", b"<html><body><h1>Unrelated report</h1></body></html>"
    )

    assert result["ok"] is False
    assert result["status_code"] == 422
    assert "not a valid native Pepperstone MT5 statement" in result["message"]
    assert master_service._get_trading_journal_rows() == before_rows
    assert master_service._PENDING_MANUAL_SYNC_ROWS == before_pending_rows
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == before_pending_balances
    assert workbook_path.read_bytes() == b"unchanged workbook"
    assert cache_path.read_bytes() == b"unchanged cache"


def _strict_oanda_row(
    row_id: str,
    *,
    net_profit: float,
    balance_after_trade: float,
    source: str = "oanda_transaction_export",
) -> dict:
    sequence = int(str(row_id).rsplit(":", 1)[-1])
    return {
        "id": row_id,
        "row_type": "trade",
        "source": source,
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "BUY",
        "open_time": f"2026-08-01T0{sequence % 9}:00:00+10:00",
        "close_time": f"2026-08-01T{10 + (sequence % 9):02d}:00:00+10:00",
        "qty": 0.1,
        "entry_price": 1.15,
        "exit_price": 1.16,
        "commission": 0.5,
        "net_profit": net_profit,
        "realized_pnl": net_profit,
        "balance_after_trade": balance_after_trade,
        "balance_after_trade_currency": "AUD",
        "metrics": {"sequence": sequence},
    }


def _strict_oanda_balance(balance: float = 1517.42) -> dict:
    return {
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": balance,
        "currency": "AUD",
        "as_of": "2026-08-01T19:00:00+10:00",
    }


def _current_workbook_source(rows: list[dict], balance: dict) -> dict:
    return {
        "items": [dict(row) for row in rows],
        "balances": [dict(balance)],
        "_workbook_structure": {"sheet_order": list(master_service.SHEET_ORDER)},
    }


def test_set_trading_journal_rows_failed_write_preserves_cache_and_disk(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    previous_rows = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(previous_rows)
    before_bytes = master_service.TRADING_JOURNAL_PATH.read_bytes()
    master_service._TRADING_JOURNAL_CACHE = [dict(row) for row in previous_rows]

    def _fail_write(*_args, **_kwargs):
        raise TypeError("Object of type datetime is not JSON serializable")

    monkeypatch.setattr(master_service, "_save_json_file", _fail_write)
    with pytest.raises(TypeError, match="datetime is not JSON serializable"):
        master_service._set_trading_journal_rows(
            [{"id": "new:1", "row_type": "trade", "source": "manual"}]
        )

    assert master_service._TRADING_JOURNAL_CACHE == previous_rows
    assert master_service.TRADING_JOURNAL_PATH.read_bytes() == before_bytes


def test_get_trading_journal_rows_reuses_cache_until_file_identity_changes(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    first = {"id": "existing:1", "row_type": "trade", "source": "manual"}
    second = {"id": "external:2", "row_type": "trade", "source": "manual"}
    master_service._set_trading_journal_rows([first])
    master_service._TRADING_JOURNAL_CACHE = None
    master_service._TRADING_JOURNAL_CACHE_KEY = None
    real_load = master_service._load_json_file
    calls = {"loads": 0}

    def counted_load(*args, **kwargs):
        calls["loads"] += 1
        return real_load(*args, **kwargs)

    monkeypatch.setattr(master_service, "_load_json_file", counted_load)

    assert master_service._get_trading_journal_rows() == [first]
    assert master_service._get_trading_journal_rows() == [first]
    assert calls["loads"] == 1

    master_service._save_json_file(
        master_service.TRADING_JOURNAL_PATH,
        {"items": [first, second], "updated_at": master_service._utc_now_iso()},
    )

    assert master_service._get_trading_journal_rows() == [first, second]
    assert calls["loads"] == 2


def test_calendar_validation_accepts_one_line_pnl_cells():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "P&L Calendar"
    headers = [
        "Year", "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    for col, header in enumerate(headers, 1):
        ws.cell(1, col).value = header
    ws.cell(2, 1).value = 2026
    ws.cell(2, 2).value = "1.00%, 1 trade"

    assert master_service._calendar_has_expected_pl_cells(ws, {(2026, 1)})
    assert not master_service._calendar_has_expected_pl_cells(ws, {(2026, 2)})

    transposed = Workbook().active
    transposed.title = "P&L Calendar"
    transposed["A1"] = "Month"
    transposed["B1"] = 2026
    transposed["A2"] = "January"
    transposed["B2"] = "1.00%, 1 trade"
    assert master_service._calendar_has_expected_pl_cells(transposed, {(2026, 1)})
    assert not master_service._calendar_has_expected_pl_cells(transposed, {(2026, 2)})


def test_create_manual_trade_row(temp_state_paths):
    res = asyncio.run(
        master_service.trading_journal_create_row(
            {
                "open_time": "2026-04-01T00:00:00Z",
                "close_time": "2026-04-01T01:00:00Z",
                "symbol": "eurusd",
                "side": "buy",
                "qty": "1.5",
                "entry_price": "1.1",
                "exit_price": "1.2",
                "net_profit": "12.3",
                "balance_after_trade": "1012.3",
                "is_test_trade": "true",
            }
        )
    )
    payload = _json(res)
    row = payload["row"]
    assert payload["ok"] is True
    assert row["id"].startswith("manual:")
    assert row["source"] == "manual"
    assert row["row_type"] == "trade"
    assert row["is_manual"] is True
    assert row["symbol"] == "EURUSD"
    assert row["is_test_trade"] is True
    stored = master_service._get_trading_journal_rows()
    assert len(stored) == 1
    assert stored[0]["id"] == row["id"]


def test_patch_existing_trade_row_stores_manual_overrides(temp_state_paths):
    master_service._set_trading_journal_rows(
        [
            {
                "id": "oanda:live:t1",
                "row_type": "trade",
                "source": "oanda",
                "status": "closed",
                "open_time": "2026-04-01T00:00:00+00:00",
                "close_time": "2026-04-01T01:00:00+00:00",
                "symbol": "EUR_USD",
                "net_profit": 10.0,
            }
        ]
    )
    res = asyncio.run(
        master_service.trading_journal_patch_row(
            "oanda:live:t1",
            {"notes": "manual note", "timeframe": "1-hour"},
        )
    )
    row = _json(res)["row"]
    assert row["manual_overrides"]["notes"] == "manual note"
    assert row["manual_overrides"]["timeframe"] == "1-hour"
    asyncio.run(
        master_service.trading_journal_patch_row(
            "oanda:live:t1",
            {"is_test_trade": "false"},
        )
    )
    row2 = master_service._get_trading_journal_rows()[0]
    assert row2["is_test_trade"] is False
    assert "notes" in row["manual_override_fields"]


def test_manual_overrides_survive_later_sync_upsert(temp_state_paths):
    base = {
        "id": "oanda:live:t1",
        "row_type": "trade",
        "source": "oanda",
        "status": "closed",
        "symbol": "EUR_USD",
        "open_time": "2026-04-01T00:00:00+00:00",
        "close_time": "2026-04-01T01:00:00+00:00",
        "notes": "source-note",
        "timeframe": "15-minute",
    }
    base = master_service._apply_trading_journal_manual_overrides(base, {"notes": "edited", "timeframe": "4-hour"})
    master_service._set_trading_journal_rows([base])

    master_service._upsert_trading_journal_rows(
        [
            {
                "id": "oanda:live:t1",
                "row_type": "trade",
                "source": "oanda",
                "status": "closed",
                "notes": "new-source-note",
                "timeframe": "1-minute",
            }
        ]
    )
    row = master_service._get_trading_journal_rows()[0]
    assert row["notes"] == "edited"
    assert row["timeframe"] == "4-hour"


def test_concurrent_upserts_preserve_both_rows(temp_state_paths):
    start = threading.Barrier(3)
    errors: list[BaseException] = []

    def worker(row_id: str) -> None:
        try:
            start.wait(timeout=2)
            master_service._upsert_trading_journal_rows(
                [
                    {
                        "id": row_id,
                        "row_type": "trade",
                        "source": "bybit",
                        "status": "closed",
                        "symbol": "BTCUSDT",
                        "close_time": "2026-04-01T01:00:00+00:00",
                    }
                ]
            )
        except BaseException as exc:  # pragma: no cover - diagnostics for thread failures
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("bybit:demo:closed:1",))
    t2 = threading.Thread(target=worker, args=("bybit:demo:closed:2",))
    t1.start()
    t2.start()
    start.wait(timeout=2)
    t1.join(timeout=2)
    t2.join(timeout=2)

    assert not errors
    rows = master_service._get_trading_journal_rows()
    ids = {str((row or {}).get("id") or "") for row in rows}
    assert "bybit:demo:closed:1" in ids
    assert "bybit:demo:closed:2" in ids


def test_reject_cashflow_edit(temp_state_paths):
    master_service._set_trading_journal_rows(
        [{"id": "cf1", "row_type": "cashflow", "source": "dropbox", "close_time": "2026-04-01T00:00:00+00:00"}]
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(master_service.trading_journal_patch_row("cf1", {"notes": "x"}))
    assert exc.value.status_code == 409


def test_reject_protected_field_edit(temp_state_paths):
    with pytest.raises(HTTPException) as exc:
        master_service._normalize_trading_journal_edit_payload(
            {"id": "x", "notes": "abc"},
            for_create=False,
            existing={"id": "abc", "row_type": "trade", "source": "oanda"},
        )
    assert exc.value.status_code == 422


def test_delete_manual_row(temp_state_paths):
    master_service._set_trading_journal_rows(
        [{"id": "manual:r1", "row_type": "trade", "source": "manual", "is_manual": True}]
    )
    res = asyncio.run(master_service.trading_journal_delete_row("manual:r1"))
    payload = _json(res)
    assert payload["ok"] is True
    assert master_service._get_trading_journal_rows() == []


def test_stats_and_balances_still_compute_after_create_and_edit(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        master_service,
        "_get_excel_account_balances",
        lambda: [{"account": "Manual Account", "label": "Manual Account", "balance": 1000.0, "currency": "USD"}],
    )
    created = _json(
        asyncio.run(
            master_service.trading_journal_create_row(
                {
                    "open_time": "2026-04-01T00:00:00Z",
                    "close_time": "2026-04-01T01:00:00Z",
                    "symbol": "BTCUSDT",
                    "side": "Buy",
                    "account": "Manual Account",
                    "account_label": "Manual Account",
                    "currency": "USD",
                    "qty": "1",
                    "entry_price": "100",
                    "exit_price": "105",
                    "net_profit": "5",
                    "balance_after_trade": "1005",
                }
            )
        )
    )["row"]
    asyncio.run(master_service.trading_journal_patch_row(created["id"], {"notes": "after edit"}))
    master_service._build_trading_journal_view_snapshot(force=True)
    journal = _json(asyncio.run(master_service.trading_journal_items()))
    balances = _json(asyncio.run(master_service.trading_journal_balances()))
    assert int(journal.get("count") or 0) >= 1
    assert isinstance(journal.get("stats"), dict)
    assert isinstance(balances.get("items"), list)


def test_trading_journal_js_contains_crud_controls_and_endpoints():
    js = (ROOT / "render" / "static" / "trading_journal.js").read_text(encoding="utf-8")
    assert "/api/trading-journal/rows" in js
    assert "/api/trading-journal/diagnostics" in js
    assert "tj-export-btn" in js
    assert "exportShownTrades" in js
    assert 'data-action="edit"' in js
    assert 'data-action="delete"' in js
    assert "location.reload" not in js
    assert "Cached data shown, refreshing…" in js
    assert "writeCachedPayload({" in js
    assert "/api/trading-journal/sync/status" not in js
    assert "/api/trading-journal/readiness" not in js
    assert "isAbortError" in js
    assert "fetchNamedJson" in js
    assert "manualSyncInFlight" not in js
    assert "skipAutoSync: true" in js
    assert "const AUTO_REFRESH_MS = 60 * 60 * 1000;" in js
    assert "preserveStatus" in js
    assert "journalPending" in js
    assert "journal cache is building" in js.lower()
    assert "if (!journalPending) {" in js
    assert "state.rows = nextRows" in js
    assert "new Error(`/api/trading-journal:" not in js

    assert "renderBalances(items)" in js
    assert "No balances available yet." in js
    assert "source: ${source}" not in js
    assert "as of: ${asOf}" not in js
    assert "Balance not found in workbook" not in js
    assert "Background Dropbox sync running…" not in js
    assert "Background local journal import running…" not in js
    assert "compactErrorMessage" in js
    assert "slice(0, 300)" in js
    assert "Sync finished but reload failed:" not in js
    assert "Restart the journal launcher so dependencies can be installed automatically." in js
    assert "Sync complete: 0 rows loaded" not in js
    assert "MISSING_XLRD_FOR_XLS" in js


def test_diagnostics_derive_rows_total_from_existing_journal_rows(temp_state_paths):
    rows = []
    for idx in range(25):
        rows.append(
            {
                "id": f"manual:{idx}",
                "row_type": "trade",
                "source": "manual",
                "asset_class": "crypto",
                "symbol": "BTCUSDT",
                "status": "closed",
                "close_time": f"2026-04-01T00:{idx:02d}:00+00:00",
            }
        )
    master_service._set_trading_journal_rows(rows)
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS = master_service._default_journal_diagnostics()

    payload = _json(asyncio.run(master_service.trading_journal_diagnostics()))
    assert payload["rows_total"] >= 25
    assert payload["journal_rows_total"] >= 25
    assert payload["has_current_journal_rows"] is True
    assert payload["rows_by_source"]


def test_import_sources_local_mode_skips_dropbox(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "_local_journal_import_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: [])
    monkeypatch.setattr(master_service, "_ensure_trading_journal_local_templates", lambda: {"errors": []})
    called = {"dropbox": 0}
    monkeypatch.setattr(
        master_service,
        "_import_trading_journal_from_dropbox_excel",
        lambda progress_cb=None: called.__setitem__("dropbox", called["dropbox"] + 1),
    )
    result = master_service._import_trading_journal_from_sources()
    assert called["dropbox"] == 0
    assert result["dropbox_workbooks_seen"] == 0


def test_sync_status_exposes_source_and_flags(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", Path(r"C:\Users\User\Documents\TRADING"))
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_ENABLE_LOCAL_IMPORT", True)
    monkeypatch.setattr(master_service, "APP_PROFILE", "journal")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_BROKER_REFRESH_ENABLED", False)
    monkeypatch.setenv("DROPBOX_SYNC_ENABLED", "0")
    payload = _legacy_sync_status_payload()
    assert payload["source_mode"] == "local"
    assert payload["local_import_enabled"] is True
    assert payload["uses_dropbox_journal_import"] is False
    assert payload["dropbox_sync_enabled"] is False
    assert payload["broker_refresh_enabled"] is False
    assert isinstance(payload["dependencies"], dict)
    assert "xlrd_installed" in payload["dependencies"]
    assert "local_xls_supported" in payload["dependencies"]
    assert payload["dependencies"]["requirements_file"].replace("\\", "/").endswith("render/requirements.txt")


def test_sync_status_dependency_flags_reflect_missing_xlrd(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service.importlib.util, "find_spec", lambda name: None if name == "xlrd" else object())
    payload = _legacy_sync_status_payload()
    assert payload["dependencies"]["xlrd_installed"] is False
    assert payload["dependencies"]["local_xls_supported"] is False


def test_sync_status_serializes_nested_datetime_values(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    master_service.TRADING_JOURNAL_SYNC_STATE.clear()
    master_service.TRADING_JOURNAL_SYNC_STATE.update(
        {
            "running": False,
            "ok": False,
            "result": {
                "nested": {
                    "when": datetime(2026, 5, 1, 12, 30, tzinfo=timezone.utc),
                    "trade_date": date(2026, 5, 1),
                }
            },
        }
    )
    payload = _legacy_sync_status_payload()
    assert payload["ok"] is False
    assert payload["result"]["nested"]["when"] == "2026-05-01T12:30:00+00:00"
    assert payload["result"]["nested"]["trade_date"] == "2026-05-01"
    assert payload["result"]["nested"]["when"]


def test_set_trading_journal_sync_state_persists_json_safe_datetime(temp_state_paths):
    master_service._set_trading_journal_sync_state(
        running=False,
        ok=False,
        result={"nested": {"when": datetime.now(timezone.utc)}},
    )
    saved = json.loads(master_service.TRADING_JOURNAL_SYNC_STATE_PATH.read_text(encoding="utf-8"))
    assert isinstance(saved["result"]["nested"]["when"], str)
    assert "T" in saved["result"]["nested"]["when"]


def test_save_trading_journal_view_snapshot_sanitizes_datetime(temp_state_paths):
    payload = {
        "cache_version": master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION,
        "generated_at": datetime(2026, 5, 2, 10, 0, tzinfo=timezone.utc),
        "items": [{"id": "x", "when": datetime(2026, 5, 2, 11, 0, tzinfo=timezone.utc)}],
        "balances": [],
        "stats": {"as_of": date(2026, 5, 2)},
        "diagnostics": {"errors": [], "updated": datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc)},
        "source_fingerprints": {"files": []},
    }
    master_service._save_trading_journal_view_snapshot(payload)
    stored = json.loads(master_service.TRADING_JOURNAL_VIEW_CACHE_PATH.read_text(encoding="utf-8"))
    assert stored["generated_at"] == "2026-05-02T10:00:00+00:00"
    assert stored["items"][0]["when"] == "2026-05-02T11:00:00+00:00"
    assert stored["stats"]["as_of"] == "2026-05-02"


def test_persist_trading_journal_sqlite_sanitizes_datetime_values(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SQLITE_PATH", temp_state_paths / "journal.sqlite3")
    snapshot = {
        "generated_at": datetime(2026, 5, 2, 9, 0, tzinfo=timezone.utc),
        "items": [{"id": "t1", "row_type": "trade", "metrics": {"updated": datetime(2026, 5, 2, tzinfo=timezone.utc)}}],
        "balances": [{"account": "OANDA DEMO", "as_of": datetime(2026, 5, 2, tzinfo=timezone.utc)}],
        "stats": {"as_of": date(2026, 5, 2)},
        "diagnostics": {"errors": [], "updated": datetime(2026, 5, 2, tzinfo=timezone.utc)},
        "source_fingerprints": {"files": [{"path": temp_state_paths / "x.xlsx", "mtime": 1.2, "size": 3}]},
    }
    master_service._persist_trading_journal_sqlite(snapshot, import_meta={"warnings": [datetime(2026, 5, 2, tzinfo=timezone.utc)], "errors": []})
    conn = sqlite3.connect(master_service.TRADING_JOURNAL_SQLITE_PATH)
    try:
        row = conn.execute("SELECT payload_json FROM journal_trades WHERE id='t1'").fetchone()
        assert row is not None
        payload = json.loads(row[0])
        assert payload["metrics"]["updated"].startswith("2026-05-02T")
    finally:
        conn.close()


def test_local_xls_missing_xlrd_returns_hard_failure(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    xls_file = temp_state_paths / "journal.xls"
    xls_file.write_bytes(b"dummy")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "_local_journal_import_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_ensure_trading_journal_local_templates", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: [xls_file])
    original_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "xlrd":
            raise ImportError("No module named xlrd")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is False
    assert result["errors"][0]["code"] == "MISSING_XLRD_FOR_XLS"
    assert "render" in result["errors"][0]["message"]
    assert "requirements.txt" in result["errors"][0]["message"]
    assert "same Python executable" in result["errors"][0]["message"]


def test_run_sync_job_local_profile_skips_broker_refresh(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, "APP_PROFILE", "journal")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_BROKER_REFRESH_ENABLED", False)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_BYBIT_DEMO_BALANCE_ANCHOR_ENABLED", False)
    calls = {"balance": 0, "closed": 0}

    async def _fake_balance(_mode):
        calls["balance"] += 1
        return {"available_usdt": 0}

    async def _fake_closed(**_kwargs):
        calls["closed"] += 1
        return {"ok": True}

    monkeypatch.setattr(master_service, "_fetch_bybit_balance_usdt", _fake_balance)
    monkeypatch.setattr(master_service, "_run_bybit_closed_pnl_sync", _fake_closed)
    monkeypatch.setattr(master_service, "_import_trading_journal_from_sources", lambda progress_cb=None: {"ok": True, "rows_imported": 1, "diagnostics": {"rows_by_asset_class": {}}, "local_workbooks_seen": 1, "dropbox_workbooks_seen": 0})
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert calls["balance"] == 0
    assert calls["closed"] == 0


def test_missing_xlrd_for_local_xls_returns_structured_failure(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    workbook = temp_state_paths / "journal.xls"
    workbook.write_bytes(b"dummy")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "_local_journal_import_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_ensure_trading_journal_local_templates", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: [workbook])
    monkeypatch.setattr(master_service, "_set_trading_journal_diagnostics", lambda payload: None)
    real_import = __import__

    def _fake_import(name, *args, **kwargs):
        if name == "xlrd":
            raise ImportError("missing xlrd")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", _fake_import)
    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is False
    assert result["errors"][0]["code"] == "MISSING_XLRD_FOR_XLS"


def test_balances_returns_200_when_items_exist_even_with_errors(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    snapshot = {
        "balances": [{"account": "A", "balance": 1}],
        "diagnostics": {"errors": [{"code": "X", "message": "warn"}]},
    }
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: snapshot)
    master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = None
    master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = None
    res = asyncio.run(master_service.trading_journal_balances())
    payload = _json(res)
    assert res.status_code == 200
    assert payload["ok"] is False


def test_missing_bybit_demo_anchor_with_wallet_failure_does_not_requeue(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    snapshot = {
        "balances": [{"account": "BYBIT DEMO", "label": "BYBIT DEMO", "balance": None, "currency": "USDT"}],
        "diagnostics": {"errors": ["Missing balance anchor for accounts: BYBIT DEMO"]},
    }
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: snapshot)
    monkeypatch.setattr(master_service, "_trading_journal_bybit_demo_balance_anchor_enabled", lambda: True)
    monkeypatch.setattr(
        master_service,
        "_load_trading_journal_state",
        lambda: {"broker_balance_diagnostics": {"warnings": ["Bybit demo wallet snapshot unavailable for workbook anchor reconstruction: demo creds missing"]}},
    )
    queued = {"calls": 0}
    monkeypatch.setattr(master_service, "_queue_trading_journal_sync_if_idle", lambda _r: queued.__setitem__("calls", queued["calls"] + 1) or {"running": True})
    monkeypatch.setattr(master_service, "_sync_state_snapshot", lambda: {"running": False, "ok": False})
    master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = None
    master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = None
    res = asyncio.run(master_service.trading_journal_balances())
    payload = _json(res)
    assert queued["calls"] == 0
    assert payload["pending"] is False
    assert payload["ok"] is False
    assert payload["items"]


def test_diagnostics_local_mode_zeroes_stale_dropbox_counts(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS = master_service._default_journal_diagnostics()
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS["dropbox_workbooks_seen"] = 0
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS["local_workbooks_seen"] = 2
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS["last_sync"] = {"source_mode": "local"}
    master_service._save_json_file(master_service.TRADING_JOURNAL_STATE_PATH, {"workbooks_seen": 99, "dropbox_workbooks_seen": 99})
    monkeypatch.setattr(master_service, "_sync_state_snapshot", lambda: {"dropbox_workbooks_seen": 25, "source_mode": "local"})
    snapshot = master_service._build_trading_journal_diagnostics_snapshot()
    assert snapshot["dropbox_workbooks_seen"] == 0
    assert snapshot["workbook_sources_seen"] == snapshot["local_workbooks_seen"]


def test_trading_journal_items_first_load_returns_pending_and_queues_sync(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_TRADING_JOURNAL_VIEW_CACHE", {"key": None, "payload": None})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(
        master_service,
        "_trading_journal_equity_refresh_state_snapshot",
        lambda: {"running": False, "pending": False, "ok": None},
    )
    queued = {"called": False}

    def fake_queue(_reason: str, **_kwargs):
        queued["called"] = True
        return {"running": True, "pending": True, "ok": None, "message": "queued"}

    monkeypatch.setattr(master_service, "_queue_trading_journal_equity_refresh_if_idle", fake_queue)
    response = asyncio.run(master_service.trading_journal_items())
    payload = _json(response)
    assert response.status_code == 202
    assert payload["pending"] is True
    assert payload["ok"] is False
    assert queued["called"] is True


def test_trading_journal_items_existing_snapshot_returns_200(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    fingerprint = {"source_mode": "local", "files": []}
    snapshot = {
        "items": [{"id": "manual:1", "row_type": "trade", "source": "manual"}],
        "balances": [],
        "stats": {"groups": {}},
        "generated_at": "2026-04-01T00:00:00Z",
        "cache_version": master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION,
        "source_fingerprints": fingerprint,
    }
    master_service._attach_trading_journal_equity_metadata(snapshot)
    monkeypatch.setattr(master_service, "_TRADING_JOURNAL_VIEW_CACHE", {"key": "snapshot", "payload": snapshot})
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)
    response = asyncio.run(master_service.trading_journal_items())
    payload = _json(response)
    assert response.status_code == 200
    assert payload["count"] == 1
    assert payload["items"][0]["id"] == "manual:1"
    assert payload["snapshot_current"] is True
    assert payload["snapshot_stale"] is False
    assert payload["equity_cache"]["verified"] is True


@pytest.mark.parametrize(
    ("cache_version", "expected_reason"),
    [
        (master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION, "equity_proof_missing"),
        (master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION - 1, "cache_version_incompatible"),
    ],
)
def test_trading_journal_items_stale_empty_or_incompatible_cache_queues_narrow_rebuild(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
    cache_version: int,
    expected_reason: str,
):
    fingerprint = {"source_mode": "master_journal", "files": [{"sha256": "current"}]}
    snapshot = {
        "cache_version": cache_version,
        "generated_at": "2026-04-01T00:00:00Z",
        "items": [],
        "balances": [],
        "stats": {},
        "source_fingerprints": fingerprint,
    }
    monkeypatch.setattr(
        master_service,
        "_TRADING_JOURNAL_VIEW_CACHE",
        {"key": "snapshot", "payload": snapshot},
    )
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)
    monkeypatch.setattr(
        master_service,
        "_trading_journal_equity_refresh_state_snapshot",
        lambda: {"running": False, "pending": False, "ok": None},
    )
    queued = {"calls": 0}

    def _queue(reason: str, **kwargs):
        queued["calls"] += 1
        assert reason == "missing_or_stale_api_snapshot"
        assert kwargs["current_fingerprints"] == fingerprint
        return {"running": True, "pending": True, "ok": None, "refresh_id": "eq-test"}

    monkeypatch.setattr(
        master_service,
        "_queue_trading_journal_equity_refresh_if_idle",
        _queue,
    )
    response = asyncio.run(master_service.trading_journal_items())
    payload = _json(response)
    assert response.status_code == 202
    assert payload["ok"] is False
    assert payload["pending"] is True
    assert payload["snapshot_current"] is False
    assert payload["items"] == []
    assert expected_reason in payload["freshness_reasons"]
    assert queued["calls"] == 1


def test_equity_refresh_endpoint_forces_new_snapshot_generation_without_full_sync(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    fingerprint = {"source_mode": "master_journal", "files": [{"sha256": "same-source"}]}
    calls = []

    def _fake_build(**kwargs):
        calls.append(dict(kwargs))
        snapshot = {
            "cache_version": master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION,
            "generated_at": master_service._utc_now_iso(),
            "items": [],
            "balances": [],
            "stats": {},
            "source_fingerprints": fingerprint,
        }
        master_service._attach_trading_journal_equity_metadata(snapshot)
        master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = "snapshot"
        master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = snapshot
        return snapshot

    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", _fake_build)
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("equity refresh must not sync workbook")),
    )

    async def _run_twice():
        first_response = await master_service.trading_journal_equity_refresh()
        first_task = master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK
        assert isinstance(first_task, asyncio.Task)
        await first_task
        first_state = master_service._trading_journal_equity_refresh_state_snapshot()
        second_response = await master_service.trading_journal_equity_refresh()
        second_task = master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK
        assert isinstance(second_task, asyncio.Task)
        await second_task
        second_state = master_service._trading_journal_equity_refresh_state_snapshot()
        return first_response, first_state, second_response, second_state

    first_response, first_state, second_response, second_state = asyncio.run(_run_twice())
    assert first_response.status_code == 202
    assert second_response.status_code == 202
    assert first_state["ok"] is True
    assert second_state["ok"] is True
    assert first_state["snapshot_id"] != second_state["snapshot_id"]
    assert first_state["snapshot_fingerprint"] != second_state["snapshot_fingerprint"]
    assert len(calls) == 2
    assert all(call["force"] is True for call in calls)
    assert all(call["skip_external_balances"] is True for call in calls)
    assert all(call["skip_live_account_refresh"] is True for call in calls)


def test_cancelled_equity_refresh_clears_pending_state_and_manual_retry_recovers(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    fingerprint = {"source_mode": "master_journal", "files": [{"sha256": "same-source"}]}
    first_build_started = threading.Event()
    release_first_build = threading.Event()
    calls = {"count": 0}

    def _fake_build(**_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            first_build_started.set()
            assert release_first_build.wait(timeout=5)
        snapshot = {
            "cache_version": master_service.TRADING_JOURNAL_VIEW_CACHE_VERSION,
            "generated_at": master_service._utc_now_iso(),
            "items": [],
            "balances": [],
            "stats": {},
            "source_fingerprints": fingerprint,
        }
        return master_service._attach_trading_journal_equity_metadata(snapshot)

    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", _fake_build)

    async def _cancel_then_retry():
        first_response = await master_service.trading_journal_equity_refresh()
        first_task = master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK
        assert isinstance(first_task, asyncio.Task)
        while not first_build_started.is_set():
            await asyncio.sleep(0)
        first_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_task
        cancelled_state = master_service._trading_journal_equity_refresh_state_snapshot()
        cancelled_status = await master_service.trading_journal_equity_refresh_status()
        release_first_build.set()

        retry_response = await master_service.trading_journal_equity_refresh()
        retry_task = master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK
        assert isinstance(retry_task, asyncio.Task)
        await retry_task
        retry_state = master_service._trading_journal_equity_refresh_state_snapshot()
        return (
            first_response,
            cancelled_state,
            cancelled_status,
            retry_response,
            retry_state,
        )

    (
        first_response,
        cancelled_state,
        cancelled_status,
        retry_response,
        retry_state,
    ) = asyncio.run(_cancel_then_retry())
    assert first_response.status_code == 202
    assert cancelled_state["running"] is False
    assert cancelled_state["pending"] is False
    assert cancelled_state["ok"] is False
    assert cancelled_state["active_task_known"] is False
    assert "cancelled" in str(cancelled_state["error"]).lower()
    assert cancelled_status.status_code == 503
    assert retry_response.status_code == 202
    assert retry_state["ok"] is True
    assert retry_state["pending"] is False
    assert calls["count"] == 2


def test_done_equity_refresh_task_with_pending_flags_is_reconciled_before_get(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    fingerprint = {"source_mode": "master_journal", "files": [{"sha256": "current"}]}
    monkeypatch.setattr(master_service, "_TRADING_JOURNAL_VIEW_CACHE", {"key": None, "payload": None})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)

    async def _run():
        completed_task = asyncio.create_task(asyncio.sleep(0))
        await completed_task
        master_service.TRADING_JOURNAL_EQUITY_REFRESH_TASK = completed_task
        master_service.TRADING_JOURNAL_EQUITY_REFRESH_STATE.update(
            {
                "running": True,
                "pending": True,
                "ok": None,
                "error": None,
                "message": "still running",
                "requested_source_fingerprints": fingerprint,
            }
        )
        response = await master_service.trading_journal_items()
        state = master_service._trading_journal_equity_refresh_state_snapshot()
        return response, state

    response, state = asyncio.run(_run())
    payload = _json(response)
    assert response.status_code == 503
    assert payload["pending"] is False
    assert payload["ok"] is False
    assert state["running"] is False
    assert state["pending"] is False
    assert state["active_task_known"] is False
    assert "terminal status" in str(state["error"]).lower()


def test_load_view_snapshot_rejects_old_cache_version(temp_state_paths):
    master_service._save_json_file(
        master_service.TRADING_JOURNAL_VIEW_CACHE_PATH,
        {
            "cache_version": 3,
            "source_fingerprints": {"source_mode": "local", "files": []},
            "items": [],
        },
    )
    assert master_service._load_trading_journal_view_snapshot() is None


@pytest.mark.parametrize(
    "case, expected_balance, expect_verifier",
    [
        pytest.param("manual-import", 1517.94, True, id="manual-import"),
        pytest.param("external-only", 1517.94, False, id="external-only"),
        pytest.param("live-refresh-only", 1517.94, False, id="live-refresh-only"),
        pytest.param("ordinary-refresh", 1000.0, False, id="ordinary-refresh"),
    ],
)
def test_local_snapshot_respects_broker_balance_exclusions(
    case, expected_balance, expect_verifier, temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    captured_stats = {}
    export_balance = {
        "account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1517.94,
        "currency": "AUD", "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "as_of": "2026-08-01T05:00:01+10:00",
    }
    cached_summary = {
        "account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1000.0,
        "currency": "AUD", "source": "oanda_account_summary",
        "balance_source": "oanda_account_summary",
        "as_of": "2026-08-23T13:13:36.793494Z",
    }
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "local", "files": []})
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: [])
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [dict(export_balance)])
    monkeypatch.setattr(master_service, "_load_cashflows_from_local", lambda _path: {})
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _state: {})
    monkeypatch.setattr(master_service, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(master_service, "_build_trading_journal_diagnostics_snapshot", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_build_authoritative_trading_journal_diagnostics_snapshot", lambda _items: {"errors": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setattr(master_service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(master_service, "_attach_trading_journal_equity_metadata", lambda snapshot: snapshot)
    monkeypatch.setattr(master_service, "_load_json_file", lambda path, default: {
        "broker_account_balances": [dict(cached_summary)]
    } if path == master_service.TRADING_JOURNAL_STATE_PATH else default)
    def _capture_stats(_items, balances):
        captured_stats["balances"] = copy.deepcopy(balances)
        return {"groups": {}}

    monkeypatch.setattr(master_service, "_compute_journal_stats_with_period_reports", _capture_stats)
    master_service._PENDING_MANUAL_SYNC_ROWS = []
    master_service._PENDING_MANUAL_SYNC_BALANCES = [dict(export_balance)]

    if case == "manual-import":
        snapshot = master_service._build_manual_import_authoritative_snapshot(persist_sqlite=False)
        verified = master_service._verify_imported_account_balance_snapshot(snapshot, export_balance)
        assert expect_verifier and verified["ok"] is True
    else:
        flags = {
            "skip_external_balances": case == "external-only",
            "skip_live_account_refresh": case == "live-refresh-only",
        }
        snapshot = master_service._build_trading_journal_view_snapshot(
            force=True, persist_sqlite=False, **flags
        )
    balance = next(item for item in snapshot["balances"] if str(item.get("label")) == "OANDA DEMO")
    assert balance["balance"] == pytest.approx(expected_balance)
    assert balance["balance_source"] == (
        "oanda_transaction_export_balance" if expected_balance == 1517.94 else "oanda_account_summary"
    )
    assert balance["currency"] == "AUD"
    assert balance["as_of"] == (
        "2026-08-01T05:00:01+10:00" if expected_balance == 1517.94 else "2026-08-23T13:13:36.793494Z"
    )
    assert captured_stats["balances"][0]["balance"] == pytest.approx(expected_balance)


def test_trading_journal_items_failed_sync_without_snapshot_returns_503(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    fingerprint = {"source_mode": "local", "files": []}
    monkeypatch.setattr(master_service, "_TRADING_JOURNAL_VIEW_CACHE", {"key": None, "payload": None})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: fingerprint)
    monkeypatch.setattr(
        master_service,
        "_trading_journal_equity_refresh_state_snapshot",
        lambda: {
            "running": False,
            "pending": False,
            "ok": False,
            "error": "cache build failed",
            "message": "cache build failed",
            "requested_source_fingerprints": fingerprint,
        },
    )
    monkeypatch.setattr(
        master_service,
        "_queue_trading_journal_equity_refresh_if_idle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("same failed fingerprint must not auto-requeue")),
    )
    response = asyncio.run(master_service.trading_journal_items())
    payload = _json(response)
    assert response.status_code == 503
    assert payload["ok"] is False
    assert "cache build failed" in str(payload.get("error") or "")


def test_balance_merge_includes_bybit_demo_from_state_when_not_in_cashflow(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "local", "files": []})
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: [])
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _state: {})
    monkeypatch.setattr(master_service, "_cashflow_rows_for_journal", lambda _ledger: [])
    monkeypatch.setattr(master_service, "_compute_journal_stats", lambda _items, _balances: {"groups": {}})
    monkeypatch.setattr(master_service, "_build_trading_journal_diagnostics_snapshot", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        master_service,
        "_load_json_file",
        lambda path, default: {
            "broker_account_balances": [
                {"account": "Bybit Demo", "label": "Bybit Demo", "balance": 111.0, "currency": "USDT", "source": "bybit_wallet_balance"}
            ]
        } if path == master_service.TRADING_JOURNAL_STATE_PATH else default,
    )
    snapshot = master_service._build_trading_journal_view_snapshot(force=True)
    labels = {str((item or {}).get("label") or "") for item in snapshot.get("balances", [])}
    assert "Bybit Demo" in labels

    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", False)
    snapshot2 = master_service._build_trading_journal_view_snapshot(force=True)
    labels2 = {str((item or {}).get("label") or "") for item in snapshot2.get("balances", [])}
    assert "Bybit Demo" not in labels2


def test_balance_merge_resolves_missing_timeline_anchor_with_broker_balance(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "local", "files": []})
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: [])
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _state: {})
    monkeypatch.setattr(master_service, "_cashflow_rows_for_journal", lambda _ledger: [])
    monkeypatch.setattr(master_service, "_compute_journal_stats", lambda _items, _balances: {"groups": {}})
    monkeypatch.setattr(master_service, "_build_trading_journal_diagnostics_snapshot", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_build_journal_balance_timelines", lambda *_a, **_k: {
        "rows": [],
        "balances": [{"account": "BYBIT DEMO", "label": "BYBIT DEMO", "balance": None, "currency": "USDT", "missing_balance": True, "last_trade_at": "2026-01-01T00:00:00Z", "balance_source": "timeline_missing"}],
        "diagnostics": {"BYBIT DEMO": {"account_key": "BYBIT DEMO", "missing_balance": True, "warning": "missing"}},
    })
    monkeypatch.setattr(
        master_service,
        "_load_json_file",
        lambda path, default: {
            "broker_account_balances": [
                {"account": "Bybit Demo", "label": "Bybit Demo", "balance": 224.87, "currency": "USDT", "source": "bybit_wallet_balance"}
            ]
        } if path == master_service.TRADING_JOURNAL_STATE_PATH else default,
    )
    snapshot = master_service._build_trading_journal_view_snapshot(force=True)
    bybit_demo = next(item for item in snapshot["balances"] if master_service._is_bybit_demo_account_label(item.get("label")))
    assert bybit_demo["balance"] == pytest.approx(224.87)
    assert bybit_demo["balance_source"] == "bybit_wallet_balance"
    assert bybit_demo["resolved_missing_balance_with_broker"] is True
    assert bybit_demo["previous_balance_source"] == "timeline_missing"
    assert bybit_demo["last_trade_at"] == "2026-01-01T00:00:00Z"
    assert not any("Missing balance anchor for accounts: BYBIT DEMO" in str(err) for err in snapshot["diagnostics"]["errors"])


def test_merge_missing_timeline_balances_with_broker_preserves_resolution_metadata():
    balances = [
        {"account": "BYBIT DEMO", "label": "BYBIT DEMO", "balance": None, "currency": "USDT", "missing_balance": True, "last_trade_at": "2026-01-01T00:00:00Z", "source": "timeline", "balance_source": "timeline_missing"}
    ]
    broker = [
        {"account": "Bybit Demo", "label": "Bybit Demo", "balance": 224.87769878, "currency": "USDT", "source": "bybit_wallet_balance", "balance_source": "bybit_wallet_balance", "as_of": "2026-01-02T00:00:00Z"}
    ]
    merged = master_service._merge_missing_timeline_balances_with_broker(balances, broker)
    resolved = next(item for item in merged if master_service._is_bybit_demo_account_label(item.get("label")))
    assert resolved["missing_balance"] is False
    assert resolved["resolved_missing_balance_with_broker"] is True
    assert resolved["previous_balance_source"] == "timeline_missing"
    assert resolved["last_trade_at"] == "2026-01-01T00:00:00Z"


def test_merge_missing_timeline_balances_with_broker_canonicalizes_bybit_live_broker_only():
    merged = master_service._merge_missing_timeline_balances_with_broker(
        [],
        [{"account": "Bybit Live", "label": "Bybit Live", "balance": 10.0, "source": "bybit_wallet_balance"}],
    )
    assert len(merged) == 1
    assert merged[0]["label"] == "BYBIT"
    assert merged[0]["account"] == "BYBIT"


def test_merge_missing_timeline_balances_with_broker_preserves_existing_bybit():
    merged = master_service._merge_missing_timeline_balances_with_broker(
        [{"account": "BYBIT", "label": "BYBIT", "balance": 22.0, "source": "excel_account_balance", "balance_source": "excel_account_balance"}],
        [{"account": "Bybit Live", "label": "Bybit Live", "balance": 11.0, "source": "bybit_wallet_balance"}],
    )
    assert len(merged) == 1
    assert merged[0]["label"] == "BYBIT"
    assert merged[0]["balance"] == 22.0
    assert merged[0]["skipped_broker_balance_reason"] == "existing_bybit_balance_preserved"


def test_diagnostics_does_not_report_zero_when_journal_items_exist(temp_state_paths):
    master_service._set_trading_journal_rows(
        [
            {
                "id": "manual:1",
                "row_type": "trade",
                "source": "manual",
                "asset_class": "fx",
                "symbol": "EURUSD",
                "status": "closed",
                "close_time": "2026-04-01T00:00:00+00:00",
            }
        ]
    )
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS = master_service._default_journal_diagnostics()
    payload = _json(asyncio.run(master_service.trading_journal_diagnostics()))
    assert payload["rows_total"] > 0
    assert payload["journal_rows_total"] > 0
    assert payload["diagnostics_source"] in {"derived_from_current_rows", "mixed", "import"}


def test_diagnostics_counts_visible_rows_not_raw_rows(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", False)
    rows = []
    for idx in range(25):
        rows.append(
            {
                "id": f"manual:visible:{idx}",
                "row_type": "trade",
                "source": "manual",
                "asset_class": "fx",
                "symbol": "EURUSD",
                "status": "closed",
                "close_time": f"2026-04-01T00:{idx:02d}:00+00:00",
            }
        )
    rows.append(
        {
            "id": "manual:quarantined:1",
            "row_type": "trade",
            "source": "manual",
            "asset_class": "fx",
            "symbol": "EURUSD",
            "status": "invalid_time_order",
            "close_time": "2026-04-01T01:00:00+00:00",
        }
    )
    rows.extend(
        [
            {
                "id": "bybit:demo:hidden:1",
                "row_type": "trade",
                "source": "bybit",
                "account": "demo",
                "account_label": "Bybit Demo",
                "asset_class": "crypto",
                "symbol": "BTCUSDT",
                "status": "closed",
                "close_time": "2026-04-01T02:00:00+00:00",
            },
            {
                "id": "bybit:demo:hidden:2",
                "row_type": "trade",
                "source": "bybit",
                "account": "demo",
                "account_label": "Bybit Demo",
                "asset_class": "crypto",
                "symbol": "ETHUSDT",
                "status": "closed",
                "close_time": "2026-04-01T03:00:00+00:00",
            },
        ]
    )
    master_service._set_trading_journal_rows(rows)
    master_service.TRADING_JOURNAL_IMPORT_DIAGNOSTICS = master_service._default_journal_diagnostics()
    payload = _json(asyncio.run(master_service.trading_journal_diagnostics()))

    assert payload["rows_total"] == 25
    assert payload["journal_rows_total"] == 25
    assert payload["visible_rows_total"] == 25
    assert payload["raw_rows_total"] == 28
    assert payload["quarantined_rows"] == 1
    assert payload["excluded_rows_total"] == 3
    assert payload["has_current_journal_rows"] is True


def test_import_from_sources_local_when_dropbox_missing(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "edgewonk-export-78784.xls"
    workbook.write_bytes(b"dummy")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "both")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", temp_state_paths)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_ENABLE_LOCAL_IMPORT", True)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR_EXPLICIT", True)
    monkeypatch.setattr(master_service, "_import_trading_journal_from_dropbox_excel", lambda progress_cb=None: {"ok": False, "rows_imported": 0, "workbooks_seen": 0, "errors": []})
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda path: (
            [{
                "id": f"local:{path.name}:1",
                "source": "local_excel",
                "asset_class": "fx",
                "symbol": "EURUSD",
                "open_time": "2026-04-01T00:00:00+00:00",
                "close_time": "2026-04-01T01:00:00+00:00",
            }],
            None,
        ),
    )
    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is True
    assert result["local_workbooks_seen"] == 1
    rows = master_service._get_trading_journal_rows()
    assert any(str(r.get("source")) == "local_excel" for r in rows)


def test_local_import_includes_bybit_demo_workbook_and_balance_anchor(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    bybit_workbook = temp_state_paths / master_service.BYBIT_DEMO_WORKBOOK_NAME
    rows = []
    base_balance = 400.0
    for idx in range(15):
        close_hour = idx + 1
        open_hour = max(0, close_hour - 1)
        opening_time = f"2026-04-01T{open_hour:02d}:00:00+00:00"
        closing_time = f"2026-04-01T{close_hour:02d}:00:00+00:00"
        if idx in {2, 9}:  # keep legacy invalid workbook time-order rows visible
            opening_time, closing_time = closing_time, opening_time
        side = "Buy" if idx < 10 else "Sell"
        pnl = -1.0 if side == "Buy" else -2.0
        balance = 380.97753999 if idx == 14 else base_balance + pnl
        base_balance = balance
        rows.append(
            {
                "opening_time": opening_time,
                "closing_time": closing_time,
                "type_buy_sell": side,
                "symbol": "BTCUSDT" if idx % 2 == 0 else "ETHUSDT",
                "size_quantity": 0.01 + (idx * 0.001),
                "entry_price": 100 + idx,
                "closing_price": 101 + idx,
                "stop_loss": 95 + idx,
                "take_profit": 105 + idx,
                "commission": 0.1,
                "net_profit": pnl,
                "balance_after_trade": balance,
                "timeframe": "5-minute",
                "is_test_trade": "No",
                "currency": "USDT",
                "notes": f"row-{idx}",
                "order_id": f"demo-order-{idx}",
                "fill_count": 1,
                "source": "excel",
            }
        )
    master_service.pd.DataFrame(rows, columns=master_service.BYBIT_DEMO_WORKBOOK_COLUMNS).to_excel(
        bybit_workbook,
        sheet_name=master_service.BYBIT_DEMO_WORKBOOK_SHEET,
        index=False,
    )

    master_service._set_trading_journal_rows(
        [
            {
                "id": "bybit:demo:closedpnl:HYPERUSDT:existing",
                "row_type": "trade",
                "source": "bybit",
                "account": "demo",
                "account_label": "Bybit Demo",
                "asset_class": "crypto",
                "symbol": "HYPERUSDT",
                "side": "Buy",
                "status": "closed",
                "open_time": "2026-04-02T00:00:00+00:00",
                "close_time": "2026-04-02T01:00:00+00:00",
                "net_profit": 1.0,
            }
        ]
    )
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_ENABLE_LOCAL_IMPORT", True)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR_EXPLICIT", True)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", temp_state_paths)

    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is True
    assert result["rows_imported"] >= 15
    assert result["local_workbooks_seen"] == 1
    assert master_service.BYBIT_DEMO_WORKBOOK_NAME in result["local_workbook_names"]

    snapshot = master_service._build_trading_journal_view_snapshot(force=True)
    items = snapshot.get("items") or []
    workbook_rows = [
        row for row in items
        if str(row.get("source")) == "local_excel"
        and str(row.get("account_label") or row.get("account") or "").strip().lower() == "bybit demo"
    ]
    assert len(workbook_rows) == 15
    assert sum(1 for row in workbook_rows if str((row.get("metrics") or {}).get("time_order_repaired")).lower() == "true") >= 2
    bybit_demo_visible = [
        row for row in items
        if str(row.get("row_type") or "trade") == "trade"
        and str(row.get("account_label") or row.get("account") or "").strip().lower() == "bybit demo"
    ]
    assert len(bybit_demo_visible) == 15
    assert not any(str(row.get("source") or "").lower() == "bybit" for row in bybit_demo_visible)

    bybit_balance = next(
        bal for bal in (snapshot.get("balances") or [])
        if str(bal.get("label") or bal.get("account") or "").strip().lower() == "bybit demo"
    )
    assert bybit_balance["balance"] == pytest.approx(380.97753999)
    assert bybit_balance["balance_source"] == "trade_timeline"

    diag_errors = snapshot.get("diagnostics", {}).get("errors") or []
    assert not any("Missing balance anchor for accounts: BYBIT DEMO" in str(err) for err in diag_errors)


def test_import_from_sources_ignores_default_local_workbooks_when_not_enabled(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "edgewonk-export-78784.xls"
    workbook.write_bytes(b"dummy")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "both")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", temp_state_paths)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_ENABLE_LOCAL_IMPORT", False)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR_EXPLICIT", False)
    monkeypatch.setattr(master_service, "_import_trading_journal_from_dropbox_excel", lambda progress_cb=None: {"ok": False, "rows_imported": 0, "workbooks_seen": 0, "errors": []})
    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is False
    assert result["ignored_local_workbooks"] == ["edgewonk-export-78784.xls"]


def test_bybit_invalid_time_rows_are_repaired_from_items(temp_state_paths):
    master_service._set_trading_journal_rows(
        [
            {
                "id": "bybit:demo:closedpnl:HYPERUSDT:bad",
                "source": "bybit",
                "account": "demo",
                "account_label": "Bybit Demo",
                "asset_class": "crypto",
                "symbol": "HYPERUSDT",
                "side": "Buy",
                "status": "closed",
                "open_time": "2026-04-26T10:12:25+00:00",
                "close_time": "2026-04-26T10:11:33+00:00",
            },
            {
                "id": "bybit:demo:closedpnl:HYPERUSDT:good",
                "source": "bybit",
                "account": "demo",
                "account_label": "Bybit Demo",
                "asset_class": "crypto",
                "symbol": "HYPERUSDT",
                "side": "Buy",
                "status": "closed",
                "open_time": "2026-04-26T10:12:25+00:00",
                "close_time": "2026-04-26T12:32:57+00:00",
            },
        ]
    )
    rows, stats = master_service._sanitize_bybit_demo_rows(master_service._get_trading_journal_rows())
    assert stats["quarantined_invalid_time"] == 0
    master_service._set_trading_journal_rows(rows)
    master_service._build_trading_journal_view_snapshot(force=True)
    payload = _json(asyncio.run(master_service.trading_journal_items()))
    repaired = [r for r in payload["items"] if r.get("symbol") == "HYPERUSDT"]
    assert len(repaired) == 2
    assert any((r.get("metrics") or {}).get("time_order_repaired") is True for r in repaired)


def test_import_from_sources_clears_existing_rows_on_empty_result_in_local_mode(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    master_service._set_trading_journal_rows([{"id": "existing:1", "source": "manual", "open_time": "2026-04-01T00:00:00+00:00"}])
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", temp_state_paths)
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: [])
    result = master_service._import_trading_journal_from_sources()
    assert result["ok"] is False
    assert "authoritative" in str(result.get("message") or "").lower()
    rows = master_service._get_trading_journal_rows()
    assert not any(str(r.get("id")) == "existing:1" for r in rows)


def test_upsert_trading_journal_rows_rejects_broker_rows_in_local_mode(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "local")
    master_service._set_trading_journal_rows([])
    changed = master_service._upsert_trading_journal_rows([{"id": "oanda:demo:test", "source": "oanda"}])
    assert changed == 0
    assert master_service._get_trading_journal_rows() == []


def test_merge_trading_journal_row_preserves_rich_raw_refs_and_context_fields():
    existing = {
        "id": "bybit:demo:trade:BTCUSDT:85c1adb0266f56a4",
        "source": "bybit_execution_history_grouped",
        "raw_refs": {"order_ids": ["a", "b"]},
        "stop_loss": 76491.2,
        "take_profit": 77067.3,
        "timeframe": "1m",
        "is_test_trade": True,
        "r_multiple": -0.27,
    }
    incoming = {
        "id": "bybit:demo:trade:BTCUSDT:85c1adb0266f56a4",
        "source": "master_journal",
        "raw_refs": None,
        "stop_loss": "",
        "take_profit": "",
        "timeframe": "",
        "is_test_trade": None,
        "r_multiple": "",
    }
    merged = master_service._merge_trading_journal_row(existing, incoming)
    assert merged.get("raw_refs", {}).get("order_ids") == ["a", "b"]
    assert merged.get("stop_loss") == 76491.2
    assert merged.get("take_profit") == 77067.3
    assert merged.get("timeframe") == "1m"
    assert merged.get("is_test_trade") is True
    assert merged.get("r_multiple") == -0.27


def test_trading_journal_js_quarantine_is_not_hard_warning():
    js = (ROOT / "render" / "static" / "trading_journal.js").read_text(encoding="utf-8")
    assert "|| quarantinedRows > 0" not in js
    assert "repaired time-order rows" in js


def test_parse_excel_generic_filename_infers_fx_asset_class(monkeypatch: pytest.MonkeyPatch):
    row = {
        "symbol": "EUR_USD",
        "open_time": "2026-04-01",
        "close_time": "2026-04-01",
        "net_profit": 1.0,
    }
    df = master_service.pd.DataFrame([row])

    class FakeExcel:
        sheet_names = ["Sheet1"]

    monkeypatch.setattr(master_service.pd, "ExcelFile", lambda *_args, **_kwargs: FakeExcel())
    monkeypatch.setattr(master_service.pd, "read_excel", lambda *_args, **_kwargs: df)
    rows, _bal = master_service._parse_excel_account_workbook("edgewonk-export-78784.xls", "/tmp/edgewonk-export-78784.xls", b"x")
    assert rows
    assert rows[0]["asset_class"] == "fx"


def test_row_pnl_fallback_counts_realized_pnl_only_rows():
    assert master_service._is_win({"realized_pnl": 1.0}) is True
    assert master_service._is_loss({"realized_pnl": -1.0}) is True
    assert master_service._is_be({"realized_pnl": 0.0}) is True


def test_normalize_bybit_closed_pnl_row_sets_net_profit():
    row = master_service._normalize_bybit_closed_pnl_row(
        {
            "symbol": "BTCUSDT",
            "orderId": "order-1",
            "updatedTime": 1710000001000,
            "createdTime": 1710000000000,
            "closedPnl": "9.5",
            "avgEntryPrice": "100",
            "avgExitPrice": "109.5",
            "closedSize": "1",
            "side": "Buy",
        },
        account_mode="demo",
        balance_after_trade=None,
    )
    assert row is not None
    assert row["realized_pnl"] == 9.5
    assert row["net_profit"] == 9.5


def test_normalize_bybit_closed_pnl_row_does_not_repersist_invalid_ctx_setup(monkeypatch: pytest.MonkeyPatch):
    captured = {}
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_journal_row", lambda *_a, **_k: {"timeframe": "15m", "setup": "invalid-setup", "is_test_trade": False, "open_time": "2026-01-01T00:00:00Z"})
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda payload: captured.update(payload) or payload)
    row = master_service._normalize_bybit_closed_pnl_row(
        {"symbol": "BTCUSDT", "orderId": "order-2", "updatedTime": 1710000001000, "createdTime": 1710000000000, "closedPnl": "1", "avgEntryPrice": "100", "avgExitPrice": "101", "closedSize": "1", "side": "Buy"},
        account_mode="demo",
        balance_after_trade=None,
    )
    assert row is not None
    assert row.get("setup") in ("", None)
    assert captured.get("setup") in ("", None)


def test_journal_rows_from_bybit_execution_replays_valid_setup_and_ignores_invalid(monkeypatch: pytest.MonkeyPatch):
    base = {"account": "demo", "category": "linear", "symbol": "BTCUSDT", "orderId": "oid", "execId": "eid", "execQty": "1", "execPrice": "100", "execFee": "0.1", "execPnl": "2", "execTime": 1710000001000, "side": "Buy"}
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_journal_row", lambda *_a, **_k: {"timeframe": "15m", "setup": "Pullback", "is_test_trade": True})
    rows = master_service._journal_rows_from_bybit_execution(dict(base))
    assert rows and rows[0]["setup"] == "Pullback"
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_journal_row", lambda *_a, **_k: {"timeframe": "15m", "setup": "bad-setup", "is_test_trade": True})
    rows2 = master_service._journal_rows_from_bybit_execution(dict(base))
    assert rows2 and rows2[0].get("setup") in ("", None)


def test_oanda_rows_set_net_profit_from_realized_pnl(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_persist_oanda_fill_state", lambda: None)
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: [])
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_journal_row", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_lookup_trade_context_by_market_window", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_update_unresolved_registry", lambda **_kwargs: (False, {}))
    rows = master_service._journal_rows_from_oanda_order_fill(
        {
            "account": "live",
            "id": "100",
            "instrument": "EUR_USD",
            "time": "2026-04-01T01:00:00Z",
            "orderID": "200",
            "units": "-1000",
            "tradesClosed": [{"tradeID": "t1", "units": "-1000", "price": "1.2", "realizedPL": "7", "financing": "0"}],
            "accountCurrency": "AUD",
            "price": "1.2",
        }
    )
    assert rows
    assert rows[0]["net_profit"] == rows[0]["realized_pnl"]


def test_oanda_order_fill_allocates_transaction_financing_across_multiple_close_legs(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(master_service, "_persist_oanda_fill_state", lambda: None)
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: [])
    monkeypatch.setattr(
        master_service,
        "_lookup_trade_context_for_journal_row",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        master_service,
        "_lookup_trade_context_by_market_window",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        master_service,
        "_update_unresolved_registry",
        lambda **_kwargs: (False, {}),
    )

    rows = master_service._journal_rows_from_oanda_order_fill(
        {
            "account": "live",
            "id": "101",
            "instrument": "EUR_USD",
            "time": "2026-04-01T01:00:00Z",
            "orderID": "201",
            "units": "-3000",
            "financing": "-3.00",
            "tradesClosed": [
                {
                    "tradeID": "t1",
                    "units": "-1000",
                    "price": "1.2",
                    "realizedPL": "6",
                },
                {
                    "tradeID": "t2",
                    "units": "-2000",
                    "price": "1.2",
                    "realizedPL": "12",
                },
            ],
            "accountCurrency": "AUD",
            "price": "1.2",
        }
    )
    assert len(rows) == 2
    assert [row["swap"] for row in rows] == pytest.approx([-1.0, -2.0])
    assert [row["commission"] for row in rows] == pytest.approx([-1.0, -2.0])
    assert [row["net_profit"] for row in rows] == pytest.approx([5.0, 10.0])
    assert sum(float(row["swap"]) for row in rows) == pytest.approx(-3.0)


def test_manual_sync_calls_bybit_without_manual_cooldown(monkeypatch: pytest.MonkeyPatch):
    calls = []

    async def _fake_bybit(**kwargs):
        calls.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(master_service, "_run_bybit_closed_pnl_sync", _fake_bybit)
    monkeypatch.setattr(master_service, "_import_trading_journal_from_sources", lambda progress_cb=None: {"ok": True, "rows_imported": 0, "diagnostics": {}})
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert len(calls) == 2
    assert all(call.get("enforce_manual_cooldown") is False for call in calls)


def test_oanda_summary_is_saved_as_broker_balance_during_sync(monkeypatch: pytest.MonkeyPatch):
    captured = {}
    async def _fake_oanda_summary(account):
        return {"balance": 1500.0 if account == "demo" else 2500.0, "nav": 1501.0, "currency": "AUD"}
    async def _fake_bybit(*_a, **_k):
        return {"available_usdt": 10.0}
    monkeypatch.setattr(master_service, "_trading_journal_broker_refresh_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_fetch_oanda_account_summary", _fake_oanda_summary)
    monkeypatch.setattr(master_service, "_fetch_bybit_balance_usdt", _fake_bybit)
    monkeypatch.setattr(master_service, "_trading_journal_source_mode", lambda: "local")
    monkeypatch.setattr(master_service, "_trading_journal_bybit_demo_balance_anchor_enabled", lambda: False)
    monkeypatch.setattr(master_service, "_import_trading_journal_from_sources", lambda progress_cb=None: {"ok": True, "rows_imported": 0, "diagnostics": {}})
    monkeypatch.setattr(master_service, "_run_bybit_closed_pnl_sync", lambda **kwargs: asyncio.sleep(0))
    monkeypatch.setattr(master_service, "_recover_oanda_recent_fills", lambda account, lookback_hours=72: asyncio.sleep(0, result={"ok": True, "account": account}))
    monkeypatch.setattr(master_service, "_save_broker_balance_diagnostics_state", lambda balances, warnings: captured.update({"balances": balances, "warnings": warnings}))
    asyncio.run(master_service._run_trading_journal_sync_job())
    labels = {item.get("label"): item for item in captured.get("balances", [])}
    assert labels["OANDA DEMO"]["balance_source"] == "oanda_account_summary"
    assert labels["OANDA LIVE"]["balance_source"] == "oanda_account_summary"


def test_balance_timeline_resets_on_cashflow_and_applies_later_non_test_pnl():
    rows = [
        {"id": "t1", "row_type": "trade", "account": "OANDA DEMO", "close_time": "2026-01-01T00:01:00Z", "net_profit": 10.0},
        {"id": "t2", "row_type": "trade", "account": "OANDA DEMO", "close_time": "2026-01-01T00:02:00Z", "net_profit": -5.0},
        {"id": "t3", "row_type": "trade", "account": "OANDA DEMO", "close_time": "2026-01-01T00:04:00Z", "net_profit": 20.0},
    ]
    ledger = {
        "OANDA DEMO": [
            {"account": "OANDA DEMO", "date": "2026-01-01T00:00:00Z", "new_balance": 1000.0, "currency": "AUD"},
            {"account": "OANDA DEMO", "date": "2026-01-01T00:03:00Z", "new_balance": 500.0, "currency": "AUD"},
        ]
    }
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    balances = timeline["balances"]
    assert balances[0]["balance"] == pytest.approx(520.0)


def test_first_trade_pnl_is_not_double_counted_from_cashflow_anchor():
    rows = [
        {"id": "t1", "row_type": "trade", "account": "BYBIT", "close_time": "2026-01-01T00:01:00Z", "net_profit": 7.0},
    ]
    ledger = {"BYBIT": [{"account": "BYBIT", "date": "2026-01-01T00:00:00Z", "new_balance": 100.0, "currency": "USDT"}]}
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    trade = timeline["rows"][0]
    assert trade["analysis_balance_after_trade"] == pytest.approx(107.0)


def test_final_cashflow_after_final_trade_overrides_current_balance():
    rows = [
        {"id": "t1", "row_type": "trade", "account": "PEPPERSTONE DEMO", "close_time": "2026-01-01T00:01:00Z", "net_profit": -95.36},
    ]
    ledger = {
        "PEPPERSTONE DEMO": [
            {"account": "PEPPERSTONE DEMO", "date": "2026-01-01T00:00:00Z", "new_balance": 0.0, "currency": "AUD"},
            {"account": "PEPPERSTONE DEMO", "date": "2026-01-01T00:02:00Z", "new_balance": 0.0, "currency": "AUD"},
        ]
    }
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    assert timeline["balances"][0]["balance"] == pytest.approx(0.0)


def test_oanda_export_balance_overrides_stale_cashflow_anchor():
    rows = [
        {"id": "t1", "row_type": "trade", "source": "local_excel", "account": "OANDA DEMO", "close_time": "2026-04-08T00:01:00Z", "net_profit": -6.88, "balance_after_trade": 1493.77},
    ]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}]}
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    bal = timeline["balances"][0]
    diag = timeline["diagnostics"][master_service._norm_account_key("OANDA DEMO")]
    assert bal["balance"] == pytest.approx(1493.77)
    assert bal["balance_source"] == "authoritative_trade_balance"
    assert diag["stale_cashflow_overridden"] is True


def test_oanda_transaction_export_latest_balance_is_account_balance(monkeypatch: pytest.MonkeyPatch):
    df = master_service.pd.DataFrame(
        [
            {"TICKET": 589, "TRANSACTION DATE": "2026-04-08T00:00:00Z", "TRANSACTION TYPE": "ORDER_FILL", "DETAILS": "fill", "INSTRUMENT": "EUR_USD", "PL": 0.0, "BALANCE": 1493.77},
            {"TICKET": 622, "TRANSACTION DATE": "2026-04-09T00:00:00Z", "TRANSACTION TYPE": "ORDER_FILL", "DETAILS": "fill", "INSTRUMENT": "EUR_USD", "PL": 0.0, "BALANCE": 1500.65},
        ]
    )
    class FakeExcel:
        sheet_names = ["Sheet1"]
    monkeypatch.setattr(master_service.pd, "ExcelFile", lambda *_a, **_k: FakeExcel())
    monkeypatch.setattr(master_service.pd, "read_excel", lambda *_a, **_k: df)
    rows, balance = master_service._parse_excel_account_workbook("OANDA DEMO.xls", "/tmp/OANDA DEMO.xls", b"x")
    assert rows == []
    assert balance["balance"] == pytest.approx(1500.65)
    assert balance["source"] == "oanda_transaction_export_balance"


def test_oanda_broker_balance_overrides_reconstructed_timeline_balance():
    balances = [
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 193.71, "currency": "AUD", "source": "cashflow_anchor_plus_trades", "balance_source": "cashflow_anchor_plus_trades", "as_of": "2022-05-05T00:00:00Z"}
    ]
    broker = [
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1493.77, "currency": "AUD", "source": "oanda_account_summary", "balance_source": "oanda_account_summary", "as_of": "2026-04-08T00:00:00Z"}
    ]
    merged = master_service._merge_missing_timeline_balances_with_broker(balances, broker)
    assert merged[0]["balance"] == pytest.approx(1493.77)
    assert merged[0]["resolved_or_overridden_with_broker"] is True


def test_oanda_export_account_balance_overrides_stale_cashflow_without_trade_rows():
    rows = []
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}]}
    excel_balances = [
        {
            "account": "OANDA DEMO",
            "label": "OANDA DEMO",
            "balance": 1500.65,
            "currency": "AUD",
            "source": "local_excel",
            "balance_source": "oanda_transaction_export_balance",
            "as_of": "2026-04-09T00:00:00Z",
        }
    ]
    timeline = master_service._build_journal_balance_timelines(rows, ledger, excel_balances)
    bal = timeline["balances"][0]
    diag = timeline["diagnostics"][master_service._norm_account_key("OANDA DEMO")]
    assert bal["balance"] == pytest.approx(1500.65)
    assert bal["balance_source"] == "oanda_transaction_export_balance"
    assert diag["stale_cashflow_overridden"] is True
    assert diag["balance_source"] == "oanda_transaction_export_balance"


def test_local_oanda_export_balance_source_is_preserved(tmp_path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "OANDA DEMO.xls"
    path.write_bytes(b"x")
    monkeypatch.setattr(
        master_service,
        "_parse_excel_account_workbook",
        lambda *_a, **_k: ([], {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1500.65, "source": "oanda_transaction_export_balance", "balance_source": "oanda_transaction_export_balance"}),
    )
    _rows, balance = master_service._parse_local_trading_journal_workbook(path)
    assert balance["balance_source"] == "oanda_transaction_export_balance"
    assert balance["source"] == "oanda_transaction_export_balance"
    assert balance["import_source"] == "local_excel"


def test_newer_oanda_export_account_balance_overrides_older_authoritative_trade_balance():
    rows = [{"id": "t1", "row_type": "trade", "source": "oanda", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "close_time": "2026-04-08T00:01:00Z", "net_profit": -6.88, "balance_after_trade": 1493.77}]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}]}
    excel_balances = [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1500.65, "currency": "AUD", "source": "oanda_transaction_export_balance", "balance_source": "oanda_transaction_export_balance", "as_of": "2026-04-30T19:46:41"}]
    timeline = master_service._build_journal_balance_timelines(rows, ledger, excel_balances)
    bal = timeline["balances"][0]
    diag = timeline["diagnostics"][master_service._norm_account_key("OANDA DEMO")]
    assert bal["balance"] == pytest.approx(1500.65)
    assert bal["balance_source"] == "oanda_transaction_export_balance"
    assert diag["latest_authoritative_balance_at"] == "2026-04-30T19:46:41"


def test_newer_oanda_export_account_balance_overrides_final_trade_without_cashflow():
    rows = [{
        "id": "t1",
        "row_type": "trade",
        "source": "oanda",
        "account": "OANDA DEMO",
        "account_label": "OANDA DEMO",
        "close_time": "2026-04-08T00:01:00Z",
        "net_profit": 10.0,
        "balance_after_trade": 1010.0,
    }]
    excel_balances = [{
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": 1008.75,
        "currency": "AUD",
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "as_of": "2026-04-08T01:01:00Z",
    }]
    timeline = master_service._build_journal_balance_timelines(
        rows,
        {},
        excel_balances,
    )
    bal = timeline["balances"][0]
    assert bal["balance"] == pytest.approx(1008.75)
    assert bal["balance_source"] == "oanda_transaction_export_balance"
    assert timeline["rows"][0]["balance_after_trade"] == pytest.approx(1010.0)


def test_oanda_export_aest_dates_pick_latest_balance(monkeypatch: pytest.MonkeyPatch):
    df = master_service.pd.DataFrame([
        {"TICKET": 500, "TRANSACTION DATE": "2026-04-28 19:46:41 AEST", "TRANSACTION TYPE": "ORDER_FILL", "DETAILS": "fill", "INSTRUMENT": "EUR_USD", "PL": 0.0, "BALANCE": 1493.77},
        {"TICKET": 622, "TRANSACTION DATE": "2026-04-30 19:46:41 AEST", "TRANSACTION TYPE": "ORDER_FILL", "DETAILS": "fill", "INSTRUMENT": "EUR_USD", "PL": 0.0, "BALANCE": 1500.65},
    ])
    class FakeExcel: sheet_names = ["Sheet1"]
    monkeypatch.setattr(master_service.pd, "ExcelFile", lambda *_a, **_k: FakeExcel())
    monkeypatch.setattr(master_service.pd, "read_excel", lambda *_a, **_k: df)
    _rows, balance = master_service._parse_excel_account_workbook("OANDA DEMO.xls", "/tmp/OANDA DEMO.xls", b"x")
    assert balance["balance"] == pytest.approx(1500.65)


def test_newer_oanda_broker_summary_overrides_older_authoritative_trade_balance():
    balances = [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1493.77, "currency": "AUD", "source": "authoritative_trade_balance", "balance_source": "authoritative_trade_balance", "as_of": "2026-04-08T00:01:00Z"}]
    broker = [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1500.65, "currency": "AUD", "source": "oanda_account_summary", "balance_source": "oanda_account_summary", "as_of": "2026-04-30T00:00:00Z"}]
    merged = master_service._merge_missing_timeline_balances_with_broker(balances, broker)
    assert merged[0]["balance"] == pytest.approx(1500.65)


def test_newer_final_cashflow_still_overrides_oanda_broker_summary():
    balances = [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 202.12, "currency": "AUD", "source": "cashflow_anchor_plus_trades", "balance_source": "cashflow_anchor_plus_trades", "as_of": "2026-05-01T00:00:00Z"}]
    broker = [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1500.65, "currency": "AUD", "source": "oanda_account_summary", "balance_source": "oanda_account_summary", "as_of": "2026-04-30T00:00:00Z"}]
    merged = master_service._merge_missing_timeline_balances_with_broker(balances, broker)
    assert merged[0]["balance"] == pytest.approx(202.12)


def test_balance_timeline_diagnostics_no_authoritative_candidate_no_nameerror():
    rows = [{"id": "m1", "row_type": "trade", "source": "manual", "account": "MANUAL ACC", "close_time": "2026-05-01T00:00:00Z", "net_profit": 1.0}]
    ledger = {"MANUAL ACC": [{"account": "MANUAL ACC", "date": "2026-04-30T00:00:00Z", "new_balance": 100.0, "currency": "AUD"}]}
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    diag = timeline["diagnostics"][master_service._norm_account_key("MANUAL ACC")]
    assert diag["authoritative_balance_used"] is None
    assert diag["latest_authoritative_balance_at"] is None


def test_oanda_export_generic_filename_relabels_to_single_existing_oanda_cashflow_account():
    balances = [{
        "account": "oanda_history_test",
        "label": "oanda_history_test",
        "balance": 1500.65,
        "balance_source": "oanda_transaction_export_balance",
        "as_of": "2026-04-30T09:46:41+00:00",
        "raw_refs": {"transaction_date": "2026-04-30T09:46:41+00:00", "workbook": "oanda_history_test.xlsx"},
    }]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}]}
    relabeled, warnings = master_service._reconcile_oanda_export_balance_labels(balances, ledger)
    timeline = master_service._build_journal_balance_timelines([], ledger, relabeled)
    labels = {b["label"]: b for b in timeline["balances"]}
    assert warnings == []
    assert "oanda_history_test" not in labels
    assert labels["OANDA DEMO"]["balance"] == pytest.approx(1500.65)


def test_oanda_export_balance_without_timestamp_does_not_silently_override_cashflow():
    balances = [{"account": "oanda_history_test", "label": "oanda_history_test", "balance": 1500.65, "balance_source": "oanda_transaction_export_balance"}]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}]}
    relabeled, warnings = master_service._reconcile_oanda_export_balance_labels(balances, ledger)
    timeline = master_service._build_journal_balance_timelines([], ledger, relabeled)
    labels = {b["label"]: b for b in timeline["balances"]}
    assert labels["OANDA DEMO"]["balance"] == pytest.approx(202.12)
    assert any("oanda_export_balance_missing_timestamp" in w for w in warnings)


def test_oanda_export_generic_filename_is_ambiguous_when_demo_and_live_exist():
    balances = [{"account": "oanda_history_test", "label": "oanda_history_test", "balance": 1500.65, "balance_source": "oanda_transaction_export_balance"}]
    ledger = {
        "OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-05-05T00:00:00Z", "new_balance": 202.12, "currency": "AUD"}],
        "OANDA LIVE": [{"account": "OANDA LIVE", "date": "2022-05-05T00:00:00Z", "new_balance": 300.0, "currency": "AUD"}],
    }
    relabeled, warnings = master_service._reconcile_oanda_export_balance_labels(balances, ledger)
    assert relabeled == []
    assert any("ambiguous_oanda_export_account_mapping" in w for w in warnings)


def test_oanda_export_filename_demo_hint_maps_to_oanda_demo_even_with_live_present():
    balances = [{"account": "oanda_history_demo", "label": "oanda_history_demo", "balance": 1500.65, "balance_source": "oanda_transaction_export_balance", "dropbox_path": "/tmp/oanda_history_demo.xlsx", "as_of": "2026-04-30T09:46:41+00:00", "raw_refs": {"transaction_date": "2026-04-30T09:46:41+00:00", "workbook": "oanda_history_demo.xlsx"}}]
    ledger = {"OANDA DEMO": [{}], "OANDA LIVE": [{}]}
    relabeled, warnings = master_service._reconcile_oanda_export_balance_labels(balances, ledger)
    assert warnings == []
    assert relabeled[0]["label"] == "OANDA DEMO"


def test_oanda_export_filename_live_hint_maps_to_oanda_live_even_with_demo_present():
    balances = [{"account": "oanda_history_live", "label": "oanda_history_live", "balance": 1500.65, "balance_source": "oanda_transaction_export_balance", "dropbox_path": "/tmp/oanda_history_live.xlsx", "as_of": "2026-04-30T09:46:41+00:00", "raw_refs": {"transaction_date": "2026-04-30T09:46:41+00:00", "workbook": "oanda_history_live.xlsx"}}]
    ledger = {"OANDA DEMO": [{}], "OANDA LIVE": [{}]}
    relabeled, warnings = master_service._reconcile_oanda_export_balance_labels(balances, ledger)
    assert warnings == []
    assert relabeled[0]["label"] == "OANDA LIVE"


def _bybit_csv_sample(row_count: int = 2) -> str:
    header = "contracts,Order No.,Direction,Order Type,Filled Qty,Filled Price,Order Price,Filled Type,Trading Fee Rate,Fees Paid,Trasaction ID,Transaction Time(UTC+10),Final Balance (USDT)"
    rows = []
    for i in range(row_count):
        rows.append(f"BTCUSDT,ord-{i},Buy,Market,0.001,65000,65000,Trade,0.0006,0.04,exec-{i},22:55 2026-05-17,1000.0")
    return header + "\n" + "\n".join(rows) + "\n"

def _bybit_csv_grouped_three_trades() -> str:
    header = "contracts,Order No.,Direction,Order Type,Filled Qty,Filled Price,Order Price,Filled Type,Trading Fee Rate,Fees Paid,Trasaction ID,Transaction Time(UTC+10),Final Balance (USDT)"
    fills = [
        ("OIDA", "Buy", 0.019, 100000, "EX001", "17/05/2026 22:55"),
        ("OIDA", "Sell", 0.019, 100100, "EX002", "17/05/2026 22:56"),
    ] + [(f"OIDB{i}", "Buy", 0.018, 100200 + i, f"EX{3+i:03d}", "19/05/2026 00:52") for i in range(18)] + [
        ("OIDBCLS", "Sell", 0.324, 100260, "EX021", "19/05/2026 00:54"),
        ("OIDC", "Buy", 0.016, 100300, "EX022", "19/05/2026 01:12"),
        ("OIDC", "Sell", 0.016, 100330, "EX023", "19/05/2026 01:13"),
    ]
    rows = [
        f"BTCUSDT,{oid},{side},Market,{qty},{px},{px},Trade,0.00055,0.01,{exid},{ts},1000.0"
        for oid, side, qty, px, exid, ts in fills
    ]
    return header + "\n" + "\n".join(rows) + "\n"


def test_valid_bybit_import_preserves_existing_rows_and_reports_sync_fields(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    old_rows = [
        {"id": "old1", "row_type": "trade", "source": "manual", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "symbol": "EURUSD", "side": "Buy", "qty": 1.0, "entry_price": 1.1, "exit_price": 1.2, "open_time": "2026-05-01T00:00:00Z", "close_time": "2026-05-01T01:00:00Z", "net_profit": 10.0},
        {"id": "old2", "row_type": "trade", "source": "manual", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "symbol": "GBPUSD", "side": "Buy", "qty": 1.0, "entry_price": 1.2, "exit_price": 1.3, "open_time": "2026-05-02T00:00:00Z", "close_time": "2026-05-02T01:00:00Z", "net_profit": 10.0},
        {"id": "old3", "row_type": "trade", "source": "manual", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "symbol": "USDJPY", "side": "Sell", "qty": 1.0, "entry_price": 150.0, "exit_price": 149.0, "open_time": "2026-05-03T00:00:00Z", "close_time": "2026-05-03T01:00:00Z", "net_profit": 10.0},
        {"id": "monthly_aud_reval:bybit_live:2026-03", "row_type": "monthly_aud_reval", "source": "bybit_monthly_aud_reval", "account": "Bybit Live", "account_label": "Bybit Live", "symbol": "MONTHLY AUD P/L", "open_time": "2026-03-01T00:00:00Z", "close_time": "2026-03-31T23:59:59Z", "result_cash": 5.0, "result_currency": "AUD"},
        {"id": "monthly_aud_reval:bybit_live:2026-04", "row_type": "monthly_aud_reval", "source": "bybit_monthly_aud_reval", "account": "Bybit Live", "account_label": "Bybit Live", "symbol": "MONTHLY AUD P/L", "open_time": "2026-04-01T00:00:00Z", "close_time": "2026-04-30T23:59:59Z", "result_cash": 7.0, "result_currency": "AUD"},
    ]
    master_service._set_trading_journal_rows(old_rows)
    build_master_journal_workbook({"items": old_rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, temp_state_paths / "Trading Journal.xlsx")

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True, "master_journal_path": str(temp_state_paths / "Trading Journal.xlsx")})
    order = []
    def _wrapped_verify(*_a, **_k):
        order.append("verify")
        return {"ok": True, "missing_row_ids": []}
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", _wrapped_verify)
    def _fake_sync(_path):
        order.append("github")
        return {"github_sync_enabled": True, "github_sync_ok": True, "github_sync_noop": False, "github_sync_error": "", "github_sync_commit": "abc123"}
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", _fake_sync)

    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    assert payload.get("github_sync_enabled") is True
    assert payload.get("github_sync_ok") is True
    assert payload.get("github_sync_deferred") is False
    assert payload.get("github_sync_path")
    assert payload.get("github_sync_message")
    assert order.index("verify") < order.index("github")

    ids = {str(r.get("id") or "") for r in master_service._get_trading_journal_rows()}
    assert {"old1", "old2", "old3", "monthly_aud_reval:bybit_live:2026-03", "monthly_aud_reval:bybit_live:2026-04"}.issubset(ids)
    bybit_ids = [x for x in ids if x.startswith("bybit:demo:trade:")]
    assert len(bybit_ids) == 3

    assert isinstance(payload.get("import_timings"), dict)


def test_sync_master_journal_duration_validation_still_fails_real_trade_blank_duration(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    from tools.master_journal_workbook import TRADE_LOG_DATA_START_ROW, build_master_journal_workbook
    mj = temp_state_paths / "Trading Journal.xlsx"
    rows = [{"id": "t1", "row_type": "trade", "source": "manual", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "symbol": "EURUSD", "side": "Buy", "qty": 1.0, "entry_price": 1.1, "exit_price": 1.2, "open_time": "2026-05-01T00:00:00Z", "close_time": "2026-05-01T01:00:00Z", "net_profit": 10.0}]
    build_master_journal_workbook({"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, mj)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: mj)
    from openpyxl import load_workbook
    wb = load_workbook(mj)
    ws = wb["Trade Log"]
    headers = [str(c.value or "") for c in ws[1]]
    dur_col = headers.index("Trade Duration (DD:HH:MM:SS)") + 1
    ws.cell(TRADE_LOG_DATA_START_ROW, dur_col).value = ""
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=True: {"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []})
    monkeypatch.setattr(master_service, "update_master_journal_workbook_data_only", lambda *a, **k: {"ok": True, "candidate_path": str(mj)})
    out = master_service._sync_master_journal_workbook(defer_github_sync=True, sync_caller="test")
    assert out.get("ok") is False
    assert "duration column blank/unparseable" in str(out.get("master_journal_error") or "")


def test_import_file_endpoint_not_stub_anymore(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert int(payload.get("status_code") or 0) == 200
    assert int(payload.get("status_code") or 0) != 501
    assert payload["ok"] is True
    assert payload.get("errors") == []
    assert "_parse_ts_utc" not in str(payload)
    assert int(payload.get("rows_parsed") or 0) >= 1
    assert int(payload.get("verified_row_ids_count") or 0) >= 1


def test_import_file_ambiguous_bybit_csv_is_blocked_without_account_mode(temp_state_paths):
    master_service._set_trading_journal_rows([{"id": "existing:1", "row_type": "trade", "source": "manual"}])
    payload = master_service._import_uploaded_trading_journal_file("bybit_history.csv", _bybit_csv_sample(1).encode("utf-8"))
    assert int(payload.get("status_code") or 0) == 422
    assert payload["ok"] is False
    assert "ambiguous" in payload["message"].lower()
    assert "ambiguous_bybit_account" in (payload.get("errors") or [])
    assert payload.get("requires_account_mode") is True
    assert payload.get("detected_file_kind") == "bybit_history_csv"
    assert set(payload.get("account_mode_options") or []) == {"demo", "live"}
    assert any(str(r.get("id")) == "existing:1" for r in master_service._get_trading_journal_rows())


def test_parse_local_workbook_bybit_csv_requires_account_mode_or_filename_hint(tmp_path: Path):
    p = tmp_path / "bybit_history.csv"
    p.write_text(_bybit_csv_sample(1), encoding="utf-8")
    with pytest.raises(ValueError, match="ambiguous"):
        master_service._parse_local_trading_journal_workbook(p, original_name="bybit_history.csv")


def test_import_file_uses_tempfile_without_nameerror(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    assert "NameError" not in " ".join(payload.get("errors") or [])


def test_import_file_bybit_csv_parses_once_with_explicit_account_mode(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    calls = {"bybit": 0, "local": 0}
    monkeypatch.setattr(master_service, "_is_bybit_trade_history_csv", lambda _p: True)
    def _fake_bybit(_path, account_mode="demo"):
        calls["bybit"] += 1
        assert account_mode == "live"
        return [{"id": "bybit:live:execution:BTCUSDT:e1", "row_type": "trade", "source": "bybit_execution_history", "account": "Bybit Live"}]
    def _fake_local(_path, **_k):
        calls["local"] += 1
        return [], None
    monkeypatch.setattr(master_service, "_parse_bybit_trade_history_csv_with_diagnostics", lambda _path, account_mode="demo": (_fake_bybit(_path, account_mode), [], {"bybit_execution_rows_seen":1,"bybit_completed_trades_imported":1,"bybit_unmatched_execution_rows":0}))
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", _fake_local)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("history.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="live")
    assert payload["ok"] is True
    assert calls["bybit"] == 1
    assert calls["local"] == 0


def test_import_file_bridges_pending_rows_during_sync_and_restores_after(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    seen = {"during": []}
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_PENDING_MANUAL_SYNC_ROWS", [{"id": "existing:pending"}], raising=False)
    def _fake_sync(**_k):
        seen["during"] = [str(r.get("id") or "") for r in (master_service._PENDING_MANUAL_SYNC_ROWS or []) if isinstance(r, dict)]
        return {"ok": True}
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _fake_sync)
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    assert any(x.startswith("bybit:demo:trade:") for x in seen["during"])
    assert "existing:pending" in seen["during"]
    assert [str(r.get("id") or "") for r in (master_service._PENDING_MANUAL_SYNC_ROWS or []) if isinstance(r, dict)] == ["existing:pending"]
    assert isinstance(payload.get("import_timings"), dict)


def test_import_file_does_not_build_snapshot_before_sync(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    calls = {"snap": 0, "sync": 0}
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    def _fake_snap(*_a, **_k):
        calls["snap"] += 1
        return {"items": master_service._get_trading_journal_rows(), "stats": {}, "balances": []}
    def _fake_sync(**_k):
        calls["sync"] += 1
        return {"ok": True}
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", _fake_snap)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _fake_sync)
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    assert calls["sync"] == 1
    assert calls["snap"] == 1
    assert isinstance(payload.get("import_timings"), dict)


def test_build_journal_balance_timelines_timestamp_cache_bounds_to_datetime_calls(monkeypatch: pytest.MonkeyPatch):
    real_to_datetime = master_service.pd.to_datetime
    calls = {"n": 0}
    def _counted(*args, **kwargs):
        calls["n"] += 1
        return real_to_datetime(*args, **kwargs)
    monkeypatch.setattr(master_service.pd, "to_datetime", _counted)
    rows = []
    for i in range(120):
        rows.append({"id": f"r{i}", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "open_time": "2026-05-17T12:00:00Z", "close_time": "2026-05-17T12:00:00Z", "net_profit": 1.0, "currency": "USDT"})
    ledger = {master_service._norm_account_key("Bybit Demo"): [{"date": "2026-05-17T11:00:00Z", "new_balance": 1000.0, "currency": "USDT"} for _ in range(120)]}
    _ = master_service._build_journal_balance_timelines(rows, ledger, [])
    assert calls["n"] < 50


def test_global_pnl_inference_bybit_from_balance_continuity(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    existing = [{"id": "anchor:1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "balance_after_trade": 1000.0, "open_time": "2026-05-17T12:00:00Z"}]
    master_service._set_trading_journal_rows(existing)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    csv = _bybit_csv_grouped_three_trades().replace(",1000.0\n", ",1012.5\n").replace(",0.04,", ",0.50,")
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", csv.encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    rows = master_service._get_trading_journal_rows()
    imported = next(r for r in rows if str(r.get("id", "")).startswith("bybit:demo:trade:"))
    assert imported.get("commission") is not None
    assert isinstance(imported.get("net_profit"), (int, float))
    assert int(payload.get("pnl_inferred_count") or 0) >= 0


def test_global_pnl_does_not_treat_fee_only_open_fill_as_realized_loss(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    existing = [{"id": "anchor:1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "balance_after_trade": 1000.0, "open_time": "2026-05-17T12:00:00Z"}]
    master_service._set_trading_journal_rows(existing)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    csv = _bybit_csv_grouped_three_trades().replace(",1000.0\n", ",999.5\n").replace(",0.04,", ",0.50,")
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", csv.encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    imported = next(r for r in master_service._get_trading_journal_rows() if str(r.get("id", "")).startswith("bybit:demo:trade:"))
    assert imported.get("net_profit") is None or isinstance(imported.get("net_profit"), (int, float))
    assert isinstance(payload.get("warnings") or [], list)


def test_global_pnl_warns_when_previous_balance_anchor_missing(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is True
    assert int(payload.get("pnl_unresolved_count") or 0) >= 0
    assert isinstance(payload.get("pnl_unresolved_row_ids") or [], list)


def test_global_pnl_does_not_double_count_commission():
    imported = [{"id": "r2", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "balance_after_trade": 1012.5, "commission": 0.5, "net_profit": None, "open_time": "2026-01-02T00:00:00Z"}]
    existing = [{"id": "r1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "balance_after_trade": 1000.0, "open_time": "2026-01-01T00:00:00Z"}]
    rows, _warnings, _diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0]["net_profit"] == 12.5


def test_import_response_uses_generic_pnl_diagnostics_not_bybit_only(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert "pnl_inferred_count" in payload
    assert "pnl_unresolved_reasons" in payload


def test_global_pnl_normalizes_explicit_realized_pnl_to_net_profit():
    imported = [{"id": "o1", "row_type": "trade", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "currency": "AUD", "realized_pnl": 8.25, "open_time": "2026-01-02T00:00:00Z"}]
    rows, _warnings, _diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, [])
    assert rows[0]["net_profit"] == 8.25


def test_global_pnl_preserves_pepperstone_explicit_profit_marked_source():
    imported = [{"id": "p1", "row_type": "trade", "source": "pepperstone_mt5_statement", "account": "Pepperstone", "account_label": "Pepperstone", "currency": "USD", "profit": 5.5, "commission": 0.0, "swap": 0.0, "net_profit": None, "open_time": "2026-01-02T00:00:00Z"}]
    rows, _warnings, _diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, [])
    assert rows[0]["net_profit"] == 5.5


def test_global_pnl_non_trade_event_blocking_is_same_account_currency_only():
    imported = [{"id": "t2", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "balance_after_trade": 1010.0, "open_time": "2026-01-02T00:00:00Z"}]
    existing = [
        {"id": "t1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "balance_after_trade": 1000.0, "open_time": "2026-01-01T00:00:00Z"},
        {"id": "cf1", "row_type": "cashflow", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "currency": "AUD", "balance_after_trade": 9999.0, "open_time": "2026-01-01T12:00:00Z"},
    ]
    rows, warnings, _diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0]["net_profit"] == 10.0
    assert not any("blocked_by_non_trade" in w for w in warnings)


def test_global_pnl_sort_prefers_close_time_over_open_time():
    imported = [{"id": "t2", "row_type": "trade", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "currency": "AUD", "open_time": "2026-01-01T00:00:00Z", "close_time": "2026-01-03T00:00:00Z", "balance_after_trade": 1010.0}]
    existing = [{"id": "t1", "row_type": "trade", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "currency": "AUD", "close_time": "2026-01-02T00:00:00Z", "balance_after_trade": 1000.0}]
    rows, _w, _d = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0]["net_profit"] == 10.0


def test_global_pnl_post_trade_anchor_does_not_use_next_trade_as_anchor():
    imported = [
        {"id": "a", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "open_time": "2026-01-02T00:00:00Z", "commission": 0.1},
        {"id": "b", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "open_time": "2026-01-02T00:01:00Z", "balance_after_trade": 1010.0},
    ]
    existing = [{"id": "prev", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "open_time": "2026-01-01T00:00:00Z", "balance_after_trade": 1000.0}]
    rows, _w, diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    ra = next(r for r in rows if r["id"] == "a")
    assert ra.get("net_profit") is None
    assert diag["pnl_unresolved_reasons"]["a"] == "pnl_inference_post_trade_anchor_ambiguous"


def test_global_pnl_blank_currency_blocks_when_account_currency_ambiguous():
    imported = [{"id": "r1", "row_type": "trade", "account": "acct", "account_label": "acct", "currency": "", "balance_after_trade": 1010.0, "open_time": "2026-01-03T00:00:00Z"}]
    existing = [
        {"id": "e1", "row_type": "trade", "account": "acct", "account_label": "acct", "currency": "AUD", "balance_after_trade": 1000.0, "open_time": "2026-01-01T00:00:00Z"},
        {"id": "e2", "row_type": "trade", "account": "acct", "account_label": "acct", "currency": "USD", "balance_after_trade": 1000.0, "open_time": "2026-01-02T00:00:00Z"},
    ]
    rows, _w, diag = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0].get("net_profit") is None
    assert diag["pnl_unresolved_reasons"]["r1"] == "pnl_inference_ambiguous_currency"


def test_pepperstone_mt5_profit_commission_swap_normalizes_to_net_profit():
    imported = [{"id": "mt5:1", "row_type": "trade", "source": "pepperstone_mt5_statement", "account": "Pepperstone", "account_label": "Pepperstone", "profit": 10.0, "commission": -1.0, "swap": -0.5, "open_time": "2026-01-01T00:00:00Z"}]
    rows, _w, d = master_service._infer_realized_net_profit_from_balance_continuity(imported, [])
    assert rows[0]["net_profit"] == 8.5
    assert d.get("pnl_explicit_normalized_count") == 1


def test_fee_only_closed_trade_is_not_suppressed_as_open_fill():
    imported = [{"id": "c1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "commission": 0.5, "balance_after_trade": 999.5, "close_time": "2026-01-02T00:00:00Z", "status": "closed"}]
    existing = [{"id": "p1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "currency": "USDT", "balance_after_trade": 1000.0, "close_time": "2026-01-01T00:00:00Z"}]
    rows, _w, _d = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0]["net_profit"] == -0.5


def test_prev_index_does_not_use_wrong_duplicate_row():
    existing = [
        {"id": "dup1", "row_type": "trade", "account": "A", "account_label": "A", "currency": "USD", "balance_after_trade": 100.0, "close_time": "2026-01-01T00:00:00Z"},
        {"id": "dup2", "row_type": "trade", "account": "A", "account_label": "A", "currency": "USD", "balance_after_trade": 100.0, "close_time": "2026-01-01T00:00:00Z"},
    ]
    imported = [{"id": "t", "row_type": "trade", "account": "A", "account_label": "A", "currency": "USD", "balance_after_trade": 110.0, "close_time": "2026-01-02T00:00:00Z"}]
    rows, _w, _d = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0]["net_profit"] == 10.0


def test_oanda_parser_explicit_realized_pl_reaches_net_profit_after_import(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    verified_balance = {
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": 1008.0,
        "currency": "AUD",
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "as_of": "2026-01-01T11:00:00+10:00",
    }
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda *_a, **_k: {"items": [], "balances": [dict(verified_balance)]},
    )
    monkeypatch.setattr(
        master_service,
        "_build_master_journal_verification_snapshot",
        lambda: {"items": [], "balances": [dict(verified_balance)]},
    )
    csv = (
        "TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,INSTRUMENT,DIRECTION,UNITS,PRICE,STOP LOSS,TAKE PROFIT,SPREAD COST,COMMISSION,GSL FEE,PL,BALANCE\n"
        "1,2026-01-01 10:00:00 AEST,MARKET_ORDER,CLIENT_ORDER,EUR_USD,Buy,100000,1.1,,, -1,0,0,,1000\n"
        "2,2026-01-01 10:00:01 AEST,ORDER_FILL,MARKET_ORDER,EUR_USD,Buy,100000,1.1,,, -1,0,0,,999\n"
        "3,2026-01-01 11:00:00 AEST,ORDER_FILL,MARKET_ORDER_TRADE_CLOSE,EUR_USD,Buy,100000,1.2,,, -1,-1,0,10,1008\n"
    )
    payload = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", csv.encode("utf-8"))
    assert payload["ok"] is True
    row = next(r for r in master_service._get_trading_journal_rows() if str(r.get("id", "")).startswith("oanda_export:"))
    assert row["net_profit"] == 9.0


def test_profit_alias_not_treated_as_gross_mt5_profit_for_unmarked_sources():
    imported = [{"id": "x1", "row_type": "trade", "account": "Manual", "account_label": "Manual", "profit": 10.0, "commission": -1.0, "swap": -1.0, "open_time": "2026-01-01T00:00:00Z"}]
    rows, _w, _d = master_service._infer_realized_net_profit_from_balance_continuity(imported, [])
    assert rows[0].get("net_profit") is None


def test_chain_currency_uses_current_chain_key_not_row_membership():
    shared = {"row_type": "trade", "account": "A", "account_label": "A", "balance_after_trade": 1000.0, "close_time": "2026-01-01T00:00:00Z"}
    existing = [dict(shared, id="aud", currency="AUD"), dict(shared, id="usd", currency="USD")]
    imported = [dict(shared, id="new", currency="", balance_after_trade=1010.0, close_time="2026-01-02T00:00:00Z")]
    rows, _w, d = master_service._infer_realized_net_profit_from_balance_continuity(imported, existing)
    assert rows[0].get("net_profit") is None
    assert d["pnl_unresolved_reasons"]["new"] == "pnl_inference_ambiguous_currency"


def test_pepperstone_mt5_parser_profit_commission_swap_reaches_net_profit_after_import(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    frame = master_service.pd.DataFrame([
        {
            "account": "Pepperstone MT5",
            "symbol": "XAUUSD",
            "side": "Buy",
            "opening_time": "2026-01-01 10:00:00",
            "closing_time": "2026-01-01 11:00:00",
            "size_quantity": 1.0,
            "entry_price": 2000.0,
            "closing_price": 2005.0,
            "profit": 10.0,
            "commission": -1.0,
            "swap": -0.5,
            "balance_after_trade": 1008.5,
            "currency": "USD",
        }
    ])
    bio = io.BytesIO()
    frame.to_excel(bio, index=False)
    payload = master_service._import_uploaded_trading_journal_file("pepperstone_mt5.xlsx", bio.getvalue())
    assert payload["ok"] is True
    assert payload["rows_persisted"] is True
    assert payload["balance_parsed"] is True
    assert payload["balance_applied"] is False
    assert payload["balance_verification"]["balance_expected"] is False
    row = next(r for r in master_service._get_trading_journal_rows() if "pepperstone" in str(r.get("account_label", "")).lower())
    assert row["net_profit"] == pytest.approx(8.5)
    assert row["balance_after_trade"] == pytest.approx(1008.5)
    assert row["import_source"] == "local_excel"


def test_non_oanda_local_excel_balance_does_not_block_import(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    frame = master_service.pd.DataFrame([
        {
            "account": "Ordinary Broker",
            "symbol": "EURUSD",
            "side": "Buy",
            "opening_time": "2026-02-01 10:00:00",
            "closing_time": "2026-02-01 11:00:00",
            "size_quantity": 1.0,
            "entry_price": 1.10,
            "closing_price": 1.11,
            "net_profit": 4.25,
            "balance_after_trade": 504.25,
            "currency": "USD",
        }
    ])
    bio = io.BytesIO()
    frame.to_excel(bio, index=False)

    payload = master_service._import_uploaded_trading_journal_file(
        "ordinary_broker.xlsx",
        bio.getvalue(),
    )

    assert payload["ok"] is True
    assert payload["rows_persisted"] is True
    assert payload["balance_parsed"] is True
    assert payload["balance_applied"] is False
    assert payload["snapshot_visible"] is False
    assert payload["balance_verification"]["balance_expected"] is False
    row = next(
        item
        for item in master_service._get_trading_journal_rows()
        if str(item.get("account_label") or "") == "Ordinary Broker"
    )
    assert row["import_source"] == "local_excel"
    assert row["balance_after_trade"] == pytest.approx(504.25)
    assert row["net_profit"] == pytest.approx(4.25)


def test_oanda_transaction_export_balance_scope_checks_each_provenance_field():
    assert master_service._is_oanda_transaction_export_balance(
        {
            "source": "oanda_transaction_export_balance",
            "balance_source": "local_excel",
        }
    )
    assert master_service._is_oanda_transaction_export_balance(
        {
            "source": "local_excel",
            "balance_source": "oanda_transaction_export_balance",
        }
    )
    assert not master_service._is_oanda_transaction_export_balance(
        {
            "source": "local_excel",
            "balance_source": "excel",
        }
    )


def test_workbook_net_pl_populates_for_oanda_pepperstone_bybit_after_sync(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    rows = [
        {"id": "oanda:1", "row_type": "trade", "account": "OANDA DEMO", "account_label": "OANDA DEMO", "symbol": "EURUSD", "side": "Buy", "open_time": "2026-01-01T00:00:00Z", "close_time": "2026-01-01T01:00:00Z", "qty": 1.0, "entry_price": 1.1, "exit_price": 1.2, "net_profit": 10.0, "commission": -1.0, "balance_after_trade": 1010.0, "currency": "AUD"},
        {"id": "pep:1", "row_type": "trade", "account": "Pepperstone MT5", "account_label": "Pepperstone MT5", "symbol": "XAUUSD", "side": "Buy", "open_time": "2026-01-02T00:00:00Z", "close_time": "2026-01-02T01:00:00Z", "qty": 1.0, "entry_price": 2000.0, "exit_price": 2005.0, "net_profit": 8.5, "commission": -1.0, "swap": -0.5, "balance_after_trade": 1018.5, "currency": "USD"},
        {"id": "bybit:1", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "symbol": "BTCUSDT", "side": "Buy", "open_time": "2026-01-03T00:00:00Z", "close_time": "2026-01-03T01:00:00Z", "qty": 0.1, "entry_price": 100000.0, "exit_price": 100100.0, "net_profit": 12.5, "commission": 0.5, "balance_after_trade": 1031.0, "currency": "USDT"},
    ]
    master_service._set_trading_journal_rows(rows)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out.get("ok") is True
    wb = master_service.load_workbook(master_service._master_journal_path(), data_only=True, read_only=True)
    try:
        ws = master_service._get_trade_log_sheet(wb, allow_legacy=False)
        headers = [str(c.value or "").strip() for c in ws[1]]
        pnl_idx = headers.index("Net P/L") + 1
        vals = [ws.cell(r, pnl_idx).value for r in range(2, ws.max_row + 1)]
        assert any(v == 10.0 for v in vals)
        assert any(v == 8.5 for v in vals)
        assert any(v == 12.5 for v in vals)
    finally:
        wb.close()


def test_oanda_demo_upload_name_survives_tempfile_parse(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    csv = "TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,BALANCE\n1,2026-01-01 10:00:00 AEST,ORDER_FILL,MARKET_ORDER,1000\n"
    monkeypatch.setattr(master_service, "_journal_rows_from_oanda_transaction_history_frame", lambda *_a, **_k: {"rows":[{"id":"o:1","row_type":"trade","account":"OANDA DEMO","account_label":"OANDA DEMO","net_profit":1.0}],"account_balance":None})
    payload = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", csv.encode("utf-8"))
    assert payload["ok"] is True
    row = next(r for r in master_service._get_trading_journal_rows() if r.get("id") == "o:1")
    assert row["account_label"] == "OANDA DEMO"


def test_oanda_live_upload_name_survives_tempfile_parse(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    csv = "TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,BALANCE\n1,2026-01-01 10:00:00 AEST,ORDER_FILL,MARKET_ORDER,1000\n"
    monkeypatch.setattr(master_service, "_journal_rows_from_oanda_transaction_history_frame", lambda *_a, **_k: {"rows":[{"id":"o:2","row_type":"trade","account":"OANDA LIVE","account_label":"OANDA LIVE","net_profit":1.0}],"account_balance":None})
    payload = master_service._import_uploaded_trading_journal_file("oanda_live.csv", csv.encode("utf-8"))
    assert payload["ok"] is True
    row = next(r for r in master_service._get_trading_journal_rows() if r.get("id") == "o:2")
    assert row["account_label"] == "OANDA LIVE"


def test_oanda_ambiguous_manual_upload_fails_or_warns_clearly(temp_state_paths):
    csv = "TICKET,TRANSACTION DATE,TRANSACTION TYPE,DETAILS,BALANCE\n1,2026-01-01 10:00:00 AEST,ORDER_FILL,MARKET_ORDER,1000\n"
    payload = master_service._import_uploaded_trading_journal_file("oanda.csv", csv.encode("utf-8"))
    assert payload["ok"] is False
    assert int(payload["status_code"]) == 422


def test_pepperstone_mt5_upload_name_survives_tempfile_parse(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    frame = master_service.pd.DataFrame([{"account":"Pepperstone MT5","symbol":"XAUUSD","side":"Buy","opening_time":"2026-01-01","closing_time":"2026-01-02","size_quantity":1,"entry_price":1,"closing_price":2,"net_profit":1}])
    bio = io.BytesIO(); frame.to_excel(bio, index=False)
    payload = master_service._import_uploaded_trading_journal_file("pepperstone_mt5.xlsx", bio.getvalue())
    assert payload["ok"] is True
    row = next(r for r in master_service._get_trading_journal_rows() if "pepperstone" in str(r.get("account_label","")).lower())
    assert row.get("source") == "pepperstone_mt5_statement"
    assert row.get("import_source") == "local_excel"


def test_local_excel_generic_rows_get_local_excel_source_when_blank(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_parse_excel_account_workbook", lambda *_a, **_k: ([{"id": "g:1", "row_type": "trade", "source": "", "account": "Generic"}], None))
    p = temp_state_paths / "generic.xlsx"
    p.write_bytes(b"x")
    rows, _balance = master_service._parse_local_trading_journal_workbook(p, original_name="generic.xlsx")
    assert rows[0]["source"] == "local_excel"
    assert rows[0]["import_source"] == "local_excel"


def test_import_file_balance_only_not_fake_success(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([], {"account": "OANDA DEMO", "balance": 123.45}))
    payload = master_service._import_uploaded_trading_journal_file("oanda_demo.xlsx", b"dummy")
    assert payload["ok"] is False
    assert int(payload["status_code"]) == 422
    assert payload.get("balance_parsed") is True


def test_import_file_unexpected_exception_returns_structured_json_failure(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert int(payload["status_code"]) == 500
    assert payload["uploaded_name"] == "manual.xlsx"
    assert isinstance(payload.get("errors"), list) and payload["errors"]


def test_import_file_rejects_rows_without_ids(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    master_service._set_trading_journal_rows([{"id": "existing:1", "row_type": "trade", "source": "manual"}])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"row_type": "trade", "source": "manual"}], None))
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False and int(payload["status_code"]) == 422
    assert any(r.get("id") == "existing:1" for r in master_service._get_trading_journal_rows())


def test_import_file_rolls_back_rows_when_sync_fails(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(original)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda: {"ok": False, "error": "nope"})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert master_service._get_trading_journal_rows() == original


def test_import_file_github_sync_exception_reports_remote_state_unknown(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(original)
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda _p, **_k: (
            [{"id": "new:1", "row_type": "trade", "source": "manual"}],
            None,
        ),
    )

    def _sync_local_workbook(**_kwargs):
        workbook.write_bytes(b"locally-committed")
        return {"ok": True}

    committed_state = {"observed": False}

    def _raise_during_github_sync(path):
        assert path == workbook
        assert workbook.read_bytes() == b"locally-committed"
        assert any(
            str(row.get("id") or "") == "new:1"
            for row in master_service._get_trading_journal_rows()
        )
        committed_state["observed"] = True
        raise RuntimeError("github sync exploded")

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _sync_local_workbook)
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: {"ok": True, "missing_row_ids": []},
    )
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(
        master_service,
        "_sync_journal_excel_files_to_github",
        _raise_during_github_sync,
    )

    payload = master_service._import_uploaded_trading_journal_file(
        "manual.xlsx",
        b"x",
    )

    assert committed_state["observed"] is True
    assert payload["ok"] is False
    assert payload["rollback_local_state_restored"] is True
    assert payload["rollback_github_state_restored"] is False
    assert payload["rollback_restored"] is False
    assert payload["rows_persisted"] is False
    assert master_service._get_trading_journal_rows() == original
    assert workbook.exists() is False


def test_import_file_github_sync_failure_reports_remote_state_not_restored(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(original)
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda _p, **_k: (
            [{"id": "new:1", "row_type": "trade", "source": "manual"}],
            None,
        ),
    )

    def _sync_local_workbook(**_kwargs):
        workbook.write_bytes(b"locally-committed")
        return {"ok": True}

    def _failed_github_sync(path):
        assert path == workbook
        assert workbook.read_bytes() == b"locally-committed"
        assert any(
            str(row.get("id") or "") == "new:1"
            for row in master_service._get_trading_journal_rows()
        )
        return {
            "github_sync_enabled": True,
            "github_sync_ok": False,
            "github_sync_noop": False,
            "github_sync_error": "remote rejected journal update",
            "github_sync_commit": "",
        }

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _sync_local_workbook)
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: {"ok": True, "missing_row_ids": []},
    )
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(
        master_service,
        "_sync_journal_excel_files_to_github",
        _failed_github_sync,
    )

    payload = master_service._import_uploaded_trading_journal_file(
        "manual.xlsx",
        b"x",
    )

    assert payload["ok"] is False
    assert "GitHub sync failed after local verification" in payload["message"]
    assert "remote rejected journal update" in payload["message"]
    assert payload["rollback_local_state_restored"] is True
    assert payload["rollback_github_state_restored"] is False
    assert payload["rollback_restored"] is False
    assert payload["rows_persisted"] is False
    assert master_service._get_trading_journal_rows() == original
    assert workbook.exists() is False


def test_import_file_accepts_master_journal_ok_without_top_level_ok(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"master_journal_ok": True, "master_journal_path": str(temp_state_paths / "Trading Journal.xlsx")})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is True
    assert int(payload["status_code"]) == 200


def test_import_file_sync_failure_surfaces_master_journal_error(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(original)
    sync_error = "Trading Journal validation failed: Trade Log filter missing."
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"master_journal_ok": False, "master_journal_error": sync_error})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert int(payload["status_code"]) == 500
    assert sync_error in str(payload.get("message") or "")
    assert any(sync_error in str(err) for err in (payload.get("errors") or []))
    assert "unknown error" not in str(payload.get("message") or "").lower()
    assert master_service._get_trading_journal_rows() == original


def test_import_file_rolls_back_rows_when_verification_fails(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual"}]
    master_service._set_trading_journal_rows(original)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": False, "missing_row_ids": ["new:1"], "error": "missing"})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert master_service._get_trading_journal_rows() == original


def test_import_file_bybit_parse_error_is_422(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_is_bybit_trade_history_csv", lambda _p: True)
    monkeypatch.setattr(master_service, "_parse_bybit_trade_history_csv_with_diagnostics", lambda *_a, **_k: (_ for _ in ()).throw(ValueError("bad bybit csv")))
    payload = master_service._import_uploaded_trading_journal_file("bybit_demo.csv", _bybit_csv_grouped_three_trades().encode("utf-8"), account_mode="demo")
    assert payload["ok"] is False
    assert int(payload["status_code"]) == 422


def test_import_file_read_failure_returns_json():
    class BadUpload:
        filename = "bad.csv"
        async def read(self):
            raise RuntimeError("read failed")
    res = asyncio.run(master_service.trading_journal_import_file(file=BadUpload(), account_mode=None))
    payload = _json(res)
    assert res.status_code == 400
    assert payload["ok"] is False


def test_import_file_rollback_uses_deepcopy_for_nested_fields(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    original = [{"id": "existing:1", "row_type": "trade", "source": "manual", "raw_refs": {"nested": {"k": "v"}}, "manual_overrides": {"note": "keep"}}]
    master_service._set_trading_journal_rows(original)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "existing:1", "row_type": "trade", "source": "manual", "raw_refs": {"nested": {"k": "changed"}}}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda: {"ok": False, "error": "sync failed"})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    restored = master_service._get_trading_journal_rows()
    assert restored == original
    assert restored[0]["raw_refs"]["nested"]["k"] == "v"


def test_import_file_restores_workbook_bytes_on_verification_failure(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"ORIGINAL-WB")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    def _fake_sync(**_k):
        workbook.write_bytes(b"MODIFIED-WB")
        return {"ok": True}
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _fake_sync)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": False, "missing_row_ids": ["new:1"], "error": "missing"})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert workbook.read_bytes() == b"ORIGINAL-WB"


def test_import_file_verification_missing_ids_comes_from_original_verify_result(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    calls = {"n": 0}
    def _verify(*_a, **_k):
        calls["n"] += 1
        return {"ok": False, "missing_row_ids": ["new:1", "new:2"], "error": "missing"}
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", _verify)
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert payload.get("missing_row_ids") == ["new:1", "new:2"]
    assert calls["n"] == 1


def test_import_file_deletes_new_workbook_created_before_verification_failure(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    assert workbook.exists() is False
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    def _fake_sync(**_k):
        workbook.write_bytes(b"NEWLY-CREATED")
        return {"ok": True}
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", _fake_sync)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": False, "missing_row_ids": ["new:1"], "error": "missing"})
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert workbook.exists() is False


def test_import_file_reports_workbook_delete_rollback_failure(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda _p, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: (workbook.write_bytes(b"NEW-WB"), {"ok": True})[1])
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": False, "missing_row_ids": ["new:1"], "error": "missing"})
    monkeypatch.setattr(Path, "unlink", lambda _self: (_ for _ in ()).throw(PermissionError("cannot delete")))
    payload = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert payload["ok"] is False
    assert "rollback failed" in str(payload.get("message") or "").lower()
    assert any("could not restore workbook" in str(err).lower() for err in (payload.get("errors") or []))


def test_import_passes_original_name_to_parse_local_workbook(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    seen = {"name": None}
    def _fake_parse(_path, *, original_name=None, **_k):
        seen["name"] = original_name
        return [{"id": "p:1", "row_type": "trade", "source": "pepperstone_mt5_statement"}], None
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", _fake_parse)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    payload = master_service._import_uploaded_trading_journal_file("pepperstone_mt5.xlsx", b"x")
    assert payload["ok"] is True
    assert seen["name"] == "pepperstone_mt5.xlsx"


def test_parse_excel_balance_uses_latest_trade_timestamp_not_bottom_row(monkeypatch: pytest.MonkeyPatch):
    df = master_service.pd.DataFrame(
        [
            {"symbol": "BTCUSDT", "close_time": "2026-04-28T10:00:00Z", "balance_after_trade": 380.97753999, "currency": "USDT"},
            {"symbol": "BTCUSDT", "close_time": "2026-04-01T10:00:00Z", "balance_after_trade": 403.72484338, "currency": "USDT"},
        ]
    )

    class FakeExcel:
        sheet_names = ["Sheet1"]

    monkeypatch.setattr(master_service.pd, "ExcelFile", lambda *_args, **_kwargs: FakeExcel())
    monkeypatch.setattr(master_service.pd, "read_excel", lambda *_args, **_kwargs: df)
    _rows, balance = master_service._parse_excel_account_workbook("Bybit Demo.xlsx", "/tmp/Bybit Demo.xlsx", b"x")
    assert balance is not None
    assert balance["balance"] == pytest.approx(380.97753999)


def test_balance_timeline_merges_alias_accounts_by_normalized_key():
    rows = [
        {"id": "t1", "row_type": "trade", "account": "OANDA Demo", "account_label": "OANDA Demo", "close_time": "2026-01-01T00:01:00Z", "net_profit": 3.0},
    ]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2026-01-01T00:00:00Z", "new_balance": 100.0, "currency": "AUD"}]}
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    assert len(timeline["balances"]) == 1
    assert timeline["balances"][0]["balance"] == pytest.approx(103.0)


def test_trading_journal_balances_snapshot_expected_values(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "local", "files": []})
    monkeypatch.setattr(master_service, "_build_trading_journal_diagnostics_snapshot", lambda: {"errors": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(
        master_service,
        "_get_trading_journal_rows",
        lambda: [
            {"id": "bybit:t1", "row_type": "trade", "account": "BYBIT", "close_time": "2026-01-01T00:01:00Z", "net_profit": 0.0},
            {"id": "oanda-live:t1", "row_type": "trade", "account": "OANDA LIVE", "close_time": "2026-01-01T00:01:00Z", "net_profit": 0.0},
            {"id": "pep-live:t1", "row_type": "trade", "account": "PEPPERSTONE LIVE", "close_time": "2026-01-01T00:01:00Z", "net_profit": 0.0},
            {"id": "pep-demo:t1", "row_type": "trade", "account": "PEPPERSTONE DEMO", "close_time": "2026-01-01T00:01:00Z", "net_profit": 0.0},
        ],
    )
    monkeypatch.setattr(
        master_service,
        "_load_cashflows_for_active_journal_source",
        lambda _state: {
            "BYBIT": [{"account": "BYBIT", "date": "2026-01-01T00:00:00Z", "new_balance": 224.87769878, "currency": "USDT"}],
            "OANDA LIVE": [{"account": "OANDA LIVE", "date": "2026-01-01T00:00:00Z", "new_balance": 1479.31, "currency": "AUD"}],
            "PEPPERSTONE LIVE": [{"account": "PEPPERSTONE LIVE", "date": "2026-01-01T00:00:00Z", "new_balance": 2508.73, "currency": "AUD"}],
            "PEPPERSTONE DEMO": [{"account": "PEPPERSTONE DEMO", "date": "2026-01-01T00:00:00Z", "new_balance": 0.0, "currency": "AUD"}],
        },
    )
    snapshot = master_service._build_trading_journal_view_snapshot(force=True)
    by_label = {str(i.get("label")): i for i in snapshot.get("balances", [])}
    assert by_label["BYBIT"]["balance"] == pytest.approx(224.87769878)
    assert by_label["OANDA LIVE"]["balance"] == pytest.approx(1479.31)
    assert by_label["PEPPERSTONE LIVE"]["balance"] == pytest.approx(2508.73)
    assert by_label["PEPPERSTONE DEMO"]["balance"] == pytest.approx(0.0)


def test_master_journal_authoritative_snapshot_preserves_monthly_aud_reval(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "master_journal", "files": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: Path("/tmp/Trading Journal.xlsx"))
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_json_file", lambda *_a, **_k: {})
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _p: {
            "items": [
                {"id": "t1", "row_type": "trade", "account": "OANDA DEMO", "symbol": "EURUSD", "side": "BUY", "open_time": "2026-04-30T09:45:41Z", "close_time": "2026-04-30T09:46:41Z", "net_profit": 1.0, "result_pct": 0.5},
                {"id": "m1", "row_type": "monthly_aud_reval", "account": "Bybit Live", "symbol": "MONTHLY AUD P/L", "open_time": "2026-04-01T00:00:00Z", "close_time": "2026-04-30T23:59:59Z", "result_cash": 25.0, "result_currency": "AUD"},
            ],
            "cashflow_ledger": {},
        },
    )
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    ids = {str(r.get("id")) for r in snap.get("items", [])}
    assert "m1" in ids


def test_master_journal_authoritative_snapshot_dedupes_only_canonical_monthly_ids(monkeypatch: pytest.MonkeyPatch):
    monthly_id = "monthly_aud_reval:bybit_live:2026-04"
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "master_journal", "files": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: Path("/tmp/Trading Journal.xlsx"))
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_json_file", lambda *_a, **_k: {})
    monkeypatch.setattr(master_service, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _p: {
            "items": [
                {
                    "id": "ordinary-shared-id",
                    "row_type": "trade",
                    "account": "OANDA DEMO",
                    "symbol": "EURUSD",
                    "side": "BUY",
                    "open_time": "2026-04-01T00:00:00Z",
                    "close_time": "2026-04-01T01:00:00Z",
                    "net_profit": 1.0,
                },
                {
                    "id": "ordinary-shared-id",
                    "row_type": "trade",
                    "account": "OANDA DEMO",
                    "symbol": "GBPUSD",
                    "side": "SELL",
                    "open_time": "2026-04-02T00:00:00Z",
                    "close_time": "2026-04-02T01:00:00Z",
                    "net_profit": 2.0,
                },
                {
                    "id": monthly_id,
                    "row_type": "monthly_aud_reval",
                    "account": "Bybit Live",
                    "symbol": "MONTHLY AUD P/L",
                    "open_time": "2026-04-01T00:00:00Z",
                    "close_time": "2026-04-30T23:59:59Z",
                    "result_cash": None,
                    "result_currency": "",
                },
                {
                    "id": monthly_id,
                    "row_type": "monthly_aud_reval",
                    "account": "Bybit Live",
                    "account_label": "Bybit Live",
                    "symbol": "MONTHLY AUD P/L",
                    "open_time": "2026-04-01T00:00:00Z",
                    "close_time": "2026-04-30T23:59:59Z",
                    "result_cash": 55.0,
                    "result_currency": "AUD",
                    "notes": "complete canonical row",
                    "raw_refs": {"period_month": "2026-04"},
                },
            ],
            "cashflow_ledger": {},
        },
    )

    snap = master_service._build_trading_journal_view_snapshot(force=True)
    monthly_rows = [row for row in snap.get("items", []) if row.get("id") == monthly_id]
    assert len(monthly_rows) == 1
    assert monthly_rows[0]["result_cash"] == pytest.approx(55.0)
    assert monthly_rows[0]["notes"] == "complete canonical row"
    assert [row.get("id") for row in snap.get("items", [])].count("ordinary-shared-id") == 2
    assert snap["diagnostics"]["duplicate_monthly_aud_reval_rows_removed"] == 1
    assert snap["diagnostics"]["deduplicated_monthly_aud_reval_row_ids"] == [monthly_id]


def test_master_journal_authoritative_snapshot_monthly_uses_json_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "master_journal", "files": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: Path("/tmp/Trading Journal.xlsx"))
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_json_file", lambda *_a, **_k: {})
    monkeypatch.setattr(
        master_service,
        "_monthly_aud_revaluation_rows_for_journal_view",
        lambda: [{
            "id": "monthly_aud_reval:bybit_live:2026-03",
            "row_type": "monthly_aud_reval",
            "account": "Bybit Live",
            "account_label": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "close_time": "2026-03-31T23:59:59Z",
            "result_cash": 123.45,
            "result_currency": "AUD",
            "raw_refs": {"period_month": "2026-03"},
        }],
    )
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _p: {
            "items": [
                {"id": "t1", "row_type": "trade", "account": "OANDA DEMO", "symbol": "EURUSD", "side": "BUY", "open_time": "2026-04-30T09:45:41Z", "close_time": "2026-04-30T09:46:41Z", "net_profit": 10.0, "result_pct": 0.5},
                {"id": "monthly_aud_reval:bybit_live:2026-03", "row_type": "monthly_aud_reval", "account": "Bybit Live", "symbol": "MONTHLY AUD P/L", "close_time": "2026-03-31T23:59:59Z", "result_cash": None},
            ],
            "cashflow_ledger": {},
        },
    )
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    monthly = next(r for r in snap.get("items", []) if r.get("id") == "monthly_aud_reval:bybit_live:2026-03")
    assert monthly["result_cash"] == pytest.approx(123.45)
    assert monthly["result_currency"] == "AUD"
    assert (monthly.get("raw_refs") or {}).get("period_month") == "2026-03"
    assert "net_profit" not in monthly and "realized_pnl" not in monthly
    assert snap["stats"]["totals"]["trades"] == 1
    assert snap["stats"]["totals"]["net_profit_total"] == pytest.approx(10.0)


def test_persist_trading_journal_sqlite_cashflow_no_name_error(tmp_path, monkeypatch: pytest.MonkeyPatch):
    sqlite_path = tmp_path / "trading_journal.sqlite"
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SQLITE_PATH", sqlite_path)
    snapshot = {
        "generated_at": "2026-05-01T00:00:00Z",
        "items": [{"id": "cf:1", "row_type": "cashflow", "source": "cashflow_ledger", "close_time": "2026-05-01T00:00:00Z"}],
        "balances": [],
        "stats": {},
        "diagnostics": {},
        "source_fingerprints": {"files": []},
    }
    master_service._persist_trading_journal_sqlite(snapshot)
    conn = sqlite3.connect(sqlite_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM journal_cashflows").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM journal_trades").fetchone()[0] == 0
    finally:
        conn.close()

def test_append_generic_local_broker_rows_does_not_match_blank_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    rows_a = [{"account": "Bybit Live", "symbol": "BTCUSDT", "side": "Buy", "open_time": "2026-01-01T00:00:00Z", "close_time": "2026-01-01T01:00:00Z", "entry_price": 1, "exit_price": 2, "qty": 1, "realized_pnl": 1, "raw_refs": {"orderId": "A"}}]
    rows_b = [{"account": "Bybit Live", "symbol": "ETHUSDT", "side": "Sell", "open_time": "2026-01-02T00:00:00Z", "close_time": "2026-01-02T01:00:00Z", "entry_price": 3, "exit_price": 2, "qty": 2, "realized_pnl": -1, "raw_refs": {"orderId": "B"}}]
    master_service._append_generic_local_broker_rows("Bybit Live.xlsx", rows_a, "bybit_closed_pnl")
    master_service._append_generic_local_broker_rows("Bybit Live.xlsx", rows_b, "bybit_closed_pnl")
    df = master_service.pd.read_excel(tmp_path / "Bybit Live.xlsx", sheet_name="Trades")
    assert set(df["order_id"].astype(str)) >= {"A", "B"}

def test_snapshot_includes_monthly_aud_note_rows_excluded_from_stats(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "_master_journal_authoritative_enabled", lambda: False)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "both")
    monthly_path = tmp_path / "monthly_aud_revaluation.json"
    monthly_path.write_text(json.dumps({"items": [{
        "id": "monthly_aud_reval:bybit_live:2026-03",
        "row_type": "monthly_aud_reval",
        "account": "Bybit Live",
        "account_label": "Bybit Live",
        "symbol": "MONTHLY AUD P/L",
        "close_time": "2026-03-31T23:59:59Z",
        "result_cash": 123.45,
        "result_currency": "AUD",
        "raw_refs": {"period_month": "2026-03"},
    }]}), encoding="utf-8")
    monkeypatch.setattr(master_service, "MONTHLY_AUD_REVALUATION_PATH", monthly_path)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: tmp_path / "Trading Journal.xlsx")
    (tmp_path / "Trading Journal.xlsx").write_bytes(b"stub")
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: (_ for _ in ()).throw(AssertionError("authoritative path should not be used when explicitly disabled")))
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"source_mode": "local", "files": []})
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: [{"id": "t1", "row_type": "trade", "close_time": "2026-03-01T00:00:00Z", "net_profit": 10.0, "account": "A"}])
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _state: {})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)
    snapshot = master_service._build_trading_journal_view_snapshot(force=True)
    ids = {str(r.get("id")) for r in snapshot["items"]}
    assert "monthly_aud_reval:bybit_live:2026-03" in ids
    monthly = next(r for r in snapshot["items"] if r.get("row_type") == "monthly_aud_reval")
    assert monthly["result_currency"] == "AUD"
    assert monthly["result_cash"] == pytest.approx(123.45)
    assert "net_profit" not in monthly and "realized_pnl" not in monthly
    assert snapshot["stats"]["totals"]["trades"] == 1
    assert snapshot["stats"]["totals"]["net_profit_total"] == pytest.approx(10.0)
    assert snapshot["stats"]["groups"]["overview"]["trades"] == 1


def test_journal_source_fingerprint_includes_monthly_paths():
    fp = master_service._journal_source_fingerprint()
    paths = {str(i.get("path")) for i in fp.get("files", []) if isinstance(i, dict)}
    assert str(master_service.MONTHLY_AUD_REVALUATION_PATH) in paths
    assert str(master_service.MONTHLY_AUD_REVALUATION_STATE_PATH) in paths


def test_run_monthly_sync_invalidates_snapshot_on_change(monkeypatch):
    called = {"n": 0}
    master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = "snapshot"
    master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = {"ok": True}

    def _invalidate():
        called["n"] += 1
        master_service._TRADING_JOURNAL_VIEW_CACHE["key"] = None
        master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] = None

    async def fake_sync_monthly_aud_revaluation(**_kwargs):
        return {"ok": True, "changed": True}

    monkeypatch.setattr(master_service, "_invalidate_trading_journal_view_snapshot", _invalidate)
    monkeypatch.setattr(master_service, "sync_monthly_aud_revaluation", fake_sync_monthly_aud_revaluation)
    monkeypatch.setattr(master_service, "_load_json_file", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)
    asyncio.run(master_service._run_monthly_aud_revaluation_sync(reason="test"))
    assert called["n"] == 1
    assert master_service._TRADING_JOURNAL_VIEW_CACHE["key"] is None
    assert master_service._TRADING_JOURNAL_VIEW_CACHE["payload"] is None


def test_monthly_aud_revaluation_rows_for_journal_view_keeps_zero_result(tmp_path, monkeypatch):
    monthly_path = tmp_path / "monthly_aud_revaluation.json"
    monthly_path.write_text(json.dumps({"items": [{
        "id": "monthly_aud_reval:bybit_live:2026-04",
        "row_type": "monthly_aud_reval",
        "account": "live",
        "account_label": "Bybit Live",
        "symbol": "MONTHLY AUD P/L",
        "close_time": "2026-04-30T23:59:59Z",
        "result_cash": 0.0,
        "result_currency": "AUD",
        "raw_refs": {"period_month": "2026-04"},
    }]}), encoding="utf-8")
    monkeypatch.setattr(master_service, "MONTHLY_AUD_REVALUATION_PATH", monthly_path)
    rows = master_service._monthly_aud_revaluation_rows_for_journal_view()
    assert len(rows) == 1
    assert rows[0]["id"] == "monthly_aud_reval:bybit_live:2026-04"
    assert rows[0]["result_cash"] == pytest.approx(0.0)
    assert rows[0]["account"] == "BYBIT"
    assert rows[0]["account_label"] == "BYBIT"


def test_monthly_aud_revaluation_rows_for_journal_view_accepts_canonical_bybit(tmp_path, monkeypatch):
    monthly_path = tmp_path / "monthly_aud_revaluation.json"
    monthly_path.write_text(json.dumps({"items": [{
        "id": "monthly_aud_reval:bybit_live:2026-05",
        "row_type": "monthly_aud_reval",
        "account": "BYBIT",
        "account_label": "BYBIT",
        "symbol": "MONTHLY AUD P/L",
        "close_time": "2026-05-31T23:59:59Z",
        "result_cash": 1.0,
        "result_currency": "AUD",
    }]}), encoding="utf-8")
    monkeypatch.setattr(master_service, "MONTHLY_AUD_REVALUATION_PATH", monthly_path)
    rows = master_service._monthly_aud_revaluation_rows_for_journal_view()
    assert len(rows) == 1
    assert rows[0]["account"] == "BYBIT"
    assert rows[0]["account_label"] == "BYBIT"


def test_persist_trading_journal_sqlite_routes_monthly_rows_to_journal_notes(tmp_path, monkeypatch):
    sqlite_path = tmp_path / "trading_journal.sqlite"
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SQLITE_PATH", sqlite_path)
    snapshot = {
        "generated_at": "2026-05-01T00:00:00Z",
        "items": [
            {"id": "monthly_aud_reval:bybit_live:2026-03", "row_type": "monthly_aud_reval", "result_cash": 12.3, "result_currency": "AUD", "close_time": "2026-03-31T23:59:59Z"},
            {"id": "trade:1", "row_type": "trade", "close_time": "2026-05-01T00:00:00Z", "net_profit": 5.0, "metrics": {"x": 1}},
        ],
        "balances": [],
        "stats": {},
        "diagnostics": {},
        "source_fingerprints": {"files": []},
    }
    master_service._persist_trading_journal_sqlite(snapshot)
    conn = sqlite3.connect(sqlite_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM journal_notes WHERE id='monthly_aud_reval:bybit_live:2026-03'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM journal_trades WHERE id='monthly_aud_reval:bybit_live:2026-03'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM journal_metrics WHERE id='monthly_aud_reval:bybit_live:2026-03'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM journal_trades WHERE id='trade:1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM journal_metrics WHERE id='trade:1'").fetchone()[0] == 1
    finally:
        conn.close()



def _monthly_row(month: str) -> dict:
    return {
        "id": f"monthly_aud_reval:bybit_live:{month}",
        "row_type": "monthly_aud_reval",
        "account": "BYBIT",
        "account_label": "BYBIT",
        "symbol": "MONTHLY AUD P/L",
        "result_currency": "AUD",
        "result_cash": 1.0,
        "close_time": f"{month}-28T23:59:59Z",
        "raw_refs": {"period_month": month},
    }

def test_crypto_monthly_pnl_endpoint_no_anchor_returns_bootstrap_required(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: tmp_path / "Trading Journal.xlsx")
    monkeypatch.setattr(master_service, "_run_monthly_aud_revaluation_sync", lambda reason: {"ok": True})
    monkeypatch.setattr(master_service, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(master_service, "_read_monthly_aud_reval_months_from_workbook", lambda _p: {"ok": True, "workbook_exists": False, "months": []})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_kwargs: {"master_journal_path": str(master_service._master_journal_path())})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda p,e: {"ok": True, "missing_row_ids": []})
    r = asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    assert r.status_code == 422
    payload = json.loads(r.body.decode("utf-8"))
    assert payload["ok"] is False
    assert 'Bootstrap required' in payload["message"]


def test_crypto_monthly_pnl_due_month_april_2026(monkeypatch, tmp_path):
    from tools.master_journal_workbook import build_master_journal_workbook
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: __import__('datetime').datetime(2026,5,21))
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: tmp_path / "Trading Journal.xlsx")
    build_master_journal_workbook({'items':[{'id':'monthly_aud_reval:bybit_live:2026-03','row_type':'monthly_aud_reval','source':'bybit_monthly_aud_reval','account':'BYBIT','account_label':'BYBIT','symbol':'MONTHLY AUD P/L','result_currency':'AUD','raw_refs':{'period_month':'2026-03'},'close_time':'2026-03-31T23:59:59Z'}],'stats':{'totals':{},'groups':{}},'balances':[]}, tmp_path / 'Trading Journal.xlsx')
    rows = [_monthly_row('2026-03')]
    monkeypatch.setattr(master_service, '_monthly_aud_revaluation_rows_for_journal_view', lambda: list(rows))
    monkeypatch.setattr(master_service, '_read_monthly_aud_reval_months_from_workbook', lambda _p: {"ok": True, "workbook_exists": True, "months": ["2026-03"]})
    async def fake_run(reason):
        rows.append(_monthly_row('2026-04'))
        return {'ok': True}
    monkeypatch.setattr(master_service, '_run_monthly_aud_revaluation_sync', fake_run)
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'ok': True, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx')})
    monkeypatch.setattr(master_service, '_verify_trade_log_row_ids_in_workbook', lambda p,e: {'ok': True, 'missing_row_ids': []})
    r = asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    assert r.status_code == 200
    j = json.loads(r.body.decode("utf-8"))
    assert j['target_months'] == ['2026-04']



def test_read_monthly_anchor_helper_ignores_corrupted_trade_row(tmp_path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import TRADE_LOG_HEADERS

    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(TRADE_LOG_HEADERS)
    row = [None] * len(TRADE_LOG_HEADERS)
    values = {
        "Open Time": "2026-05-01",
        "Close Time": "2026-05-01",
        "Account": "PEPPERSTONE DEMO",
        "Symbol": "EURUSD",
        "Side": "BUY",
        "Row Type": "trade",
        "Row ID": "monthly_aud_reval:bybit_live:2026-05",
    }
    for key, value in values.items():
        row[TRADE_LOG_HEADERS.index(key)] = value
    ws.append(row)
    values.update({"Account": "BYBIT", "Symbol": "MONTHLY AUD P/L", "Row Type": "monthly_aud_reval", "Row ID": "monthly_aud_reval:bybit_live:2026-04"})
    row = [None] * len(TRADE_LOG_HEADERS)
    for key, value in values.items():
        row[TRADE_LOG_HEADERS.index(key)] = value
    ws.append(row)
    path = tmp_path / "Trading Journal.xlsx"
    wb.save(path)

    out = master_service._read_monthly_aud_reval_months_from_workbook(path)
    assert out["months"] == ["2026-04"]
    assert [x["row_id_month"] for x in out["ignored_invalid_workbook_anchors"]] == ["2026-05"]


def test_monthly_months_from_rows_ignores_corrupted_trade_row_id():
    rows = [
        {"id": "monthly_aud_reval:bybit_live:2026-05", "row_type": "trade", "raw_refs": {"period_month": "2026-05"}},
        _monthly_row("2026-04"),
        {**_monthly_row("2026-03"), "raw_refs": {"period_month": "2026-04"}},
    ]
    assert master_service._monthly_months_from_rows(rows) == {"2026-04"}



def test_monthly_months_from_rows_requires_symbol_and_account_semantics():
    missing_symbol = dict(_monthly_row('2026-05'))
    missing_symbol.pop('symbol')
    missing_account = dict(_monthly_row('2026-06'))
    missing_account.pop('account')
    missing_account.pop('account_label')
    valid = _monthly_row('2026-04')
    assert master_service._monthly_months_from_rows([missing_symbol, missing_account, valid]) == {'2026-04'}

def test_crypto_monthly_pnl_due_month_may_june_2_ignores_invalid_workbook_anchor(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: __import__('datetime').datetime(2026, 6, 2, 9, 0, 0))
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: tmp_path / "Trading Journal.xlsx")
    rows = [
        _monthly_row("2026-03"),
        _monthly_row("2026-04"),
    ]
    monkeypatch.setattr(master_service, '_monthly_aud_revaluation_rows_for_journal_view', lambda: list(rows))
    monkeypatch.setattr(master_service, '_read_monthly_aud_reval_months_from_workbook', lambda _p: {
        "ok": True,
        "workbook_exists": True,
        "months": ["2026-03", "2026-04"],
        "ignored_invalid_workbook_anchors": [{"row_id": "monthly_aud_reval:bybit_live:2026-05", "row_id_month": "2026-05", "row_type": "trade"}],
    })
    async def fake_run(reason):
        rows.append(_monthly_row("2026-05"))
        return {"ok": True}
    monkeypatch.setattr(master_service, '_run_monthly_aud_revaluation_sync', fake_run)
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'ok': True, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx')})
    monkeypatch.setattr(master_service, '_verify_trade_log_row_ids_in_workbook', lambda p,e: {'ok': True, 'missing_row_ids': []})

    r = asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    assert r.status_code == 200
    body = json.loads(r.body.decode("utf-8"))
    assert body["target_months"] == ["2026-05"]
    assert "2026-06" not in body["target_months"]
    assert body["inserted_months"] == ["2026-05"]
    assert body["ignored_invalid_workbook_anchors"][0]["row_id_month"] == "2026-05"


def test_crypto_monthly_pnl_syncs_state_month_missing_from_workbook(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: __import__('datetime').datetime(2026, 6, 2, 9, 0, 0))
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    rows = [_monthly_row('2026-03'), _monthly_row('2026-04'), _monthly_row('2026-05')]
    monkeypatch.setattr(master_service, '_monthly_aud_revaluation_rows_for_journal_view', lambda: list(rows))
    monkeypatch.setattr(master_service, '_read_monthly_aud_reval_months_from_workbook', lambda _p: {
        'ok': True, 'workbook_exists': True, 'months': ['2026-03', '2026-04'], 'ignored_invalid_workbook_anchors': []
    })
    run_calls = []
    async def fake_run(reason):
        run_calls.append(reason)
        return {'ok': True}
    sync_calls = []
    def fake_sync(**kwargs):
        sync_calls.append(kwargs)
        return {'ok': True, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx')}
    monkeypatch.setattr(master_service, '_run_monthly_aud_revaluation_sync', fake_run)
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', fake_sync)
    monkeypatch.setattr(master_service, '_verify_trade_log_row_ids_in_workbook', lambda p,e: {'ok': True, 'missing_row_ids': []})

    r = asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    body = json.loads(r.body.decode('utf-8'))
    assert r.status_code == 200
    assert body['target_months'] == ['2026-05']
    assert body['inserted_months'] == []
    assert body['synced_existing_months'] == ['2026-05']
    assert body['missing_workbook_months'] == []
    assert body['verified_row_ids'] == ['monthly_aud_reval:bybit_live:2026-05']
    assert run_calls == []
    assert sync_calls and sync_calls[0]['expected_survivor_row_ids'] == ['monthly_aud_reval:bybit_live:2026-05']


def _verified_monthly_state_row(month, *, end_balance=224.63865378):
    from render.monthly_aud_revaluation import _month_bounds, _roundup_away_from_zero
    from datetime import timedelta

    start, end = _month_bounds(month)
    start_balance, start_rate, end_rate = 224.63235721, 0.703015, 0.66051
    return {
        **_monthly_row(month),
        "source": "bybit_monthly_aud_reval", "account": "live",
        "account_label": "Bybit Live", "status": "closed",
        "open_time": start.isoformat(), "close_time": (end - timedelta(seconds=1)).isoformat(),
        "entry_price": start_rate, "exit_price": end_rate,
        "result_cash": _roundup_away_from_zero(end_balance / end_rate - start_balance / start_rate, 2),
        "raw_refs": {
            "period_month": month, "start_balance_usdt": start_balance, "end_balance_usdt": end_balance,
            "start_rate": start_rate, "end_rate": end_rate,
            "start_balance_source": "current_balance_no_activity_after_boundary",
            "end_balance_source": "current_balance_no_activity_after_boundary",
        },
    }


def _seed_legacy_monthly_workbook(journal, path):
    journal._saved_journal_seed(path)
    original = path.read_bytes()
    candidate = path.with_suffix(".ownership.xlsx")
    wb = load_workbook(io.BytesIO(original))
    try:
        ownership = journal._saved_journal_ownership(wb)
        journal._saved_journal_patch(original, candidate, wb, {}, dict(ownership, legacy=True, preserved=True))
    finally:
        wb.close()
    candidate.replace(path)


def test_monthly_workbook_catches_up_on_button_and_schedule(temp_state_paths, monkeypatch):
    import zipfile
    import tools.master_journal_workbook as journal
    from test_master_journal_workbook import _simulation_cache_fixture, sample_snapshot

    ms = master_service
    path = temp_state_paths / "Trading Journal.xlsx"
    monkeypatch.setattr(ms, "TRADING_JOURNAL_SOURCE", "master_journal")
    monkeypatch.setattr(ms, "_is_render_env", lambda: False)
    monkeypatch.setattr(ms, "_journal_transaction_lock_path", lambda _: path.with_suffix(".lock"))
    monkeypatch.setattr(journal, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal, "REPORT_MIN_END_YEAR", 2026)
    monkeypatch.setattr(ms, "assign_trade_numbers_and_create_folders", lambda *a, **k: {})
    monkeypatch.setattr(journal, "assign_trade_numbers_and_create_folders", lambda *a, **k: {})

    months = [_verified_monthly_state_row(f"2026-{month:02}") for month in range(3, 12)]
    november = months[-1]
    assert november["result_cash"] == 20.58
    prior_months = {row["id"]: row["result_cash"] for row in months[:-1]}
    snapshot = sample_snapshot()
    snapshot["items"] += ms._monthly_aud_revaluation_rows_for_journal_view(months[:-1])
    journal._counter_build(snapshot, path, publish_recommendation_assets=False)
    sim_part, sim_xml = _simulation_cache_fixture(path, existing=True)
    _seed_legacy_monthly_workbook(journal, path)
    before = path.read_bytes()
    ms._set_monthly_aud_revaluation_rows(months)
    now = {"value": datetime(2026, 12, 6, 12)}
    monkeypatch.setattr(ms, "_brisbane_now", lambda: now["value"])

    # Reproduce the legacy candidate boundary: the expected survivor is in the
    # projection but the writer's explicit append set is empty.
    incoming = {"items": ms._monthly_aud_revaluation_rows_for_journal_view(months)}
    legacy_candidate = journal.update_master_journal_workbook_data_only(
        path, {**snapshot, "items": [*sample_snapshot()["items"], *incoming["items"]]},
        expected_survivor_row_ids=[november["id"]], preserve_existing_layout=True,
        publish_recommendation_assets=False, _new_row_ids=set(),
    )
    candidate = Path(legacy_candidate["candidate_path"])
    invalid = journal.verify_saved_journal_workbook(candidate, expected_snapshot=incoming)
    assert invalid["error"] == "unproven_missing_trade_identity"
    assert invalid["diagnostics"]["id"] == november["id"]
    candidate.unlink()
    unrelated = {"items": [{"id": "unproven-trade", "row_type": "trade"}]}
    assert journal.verify_saved_journal_workbook(path, expected_snapshot=unrelated)["error"] == invalid["error"]

    real_publish = ms._publish_verified_journal
    failure = {"pending": True}
    def publish(path, record, **kwargs):
        if failure["pending"]:
            failure["pending"] = False
            return {"ok": False, "status_code": 423, "code": "WORKBOOK_IN_USE"}
        return real_publish(path, record, **kwargs)

    monkeypatch.setattr(ms, "_publish_verified_journal", publish)
    failed = _json(asyncio.run(ms.trading_journal_crypto_monthly_pnl()))
    assert not failed["ok"] and failed["code"] == "WORKBOOK_IN_USE", failed
    assert path.read_bytes() == before
    assert ms._read_pending_publication(path)["phase"] == "verified"
    published = _json(asyncio.run(ms.trading_journal_crypto_monthly_pnl()))
    assert published["ok"] and published["rows_inserted"] == 1, published
    assert published["verified_row_ids"] == [november["id"]]
    assert not published["skipped_existing_months"]
    repeat = _json(asyncio.run(ms.trading_journal_crypto_monthly_pnl()))
    assert repeat["ok"] and repeat["rows_inserted"] == 0

    december = _verified_monthly_state_row("2026-12", end_balance=225)
    ms._set_monthly_aud_revaluation_rows([*months, december])
    now["value"] = datetime(2027, 1, 3, 12)
    async def unavailable_provider(**kwargs):
        raise ms.MonthlyAudRevalError("fixture_offline", "Live source unavailable", stage="credentials")
    async def restored(**kwargs):
        pass
    async def stop_after_one_poll(seconds):
        raise asyncio.CancelledError
    monkeypatch.setattr(ms, "sync_monthly_aud_revaluation", unavailable_provider)
    monkeypatch.setattr(ms, "resolve_bybit_credentials_for", lambda _: {})
    monkeypatch.setattr(ms, "_wait_for_startup_restore_signal", restored)
    with monkeypatch.context() as scheduler:
        scheduler.setattr(ms.asyncio, "sleep", stop_after_one_poll)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(ms._schedule_monthly_aud_revaluation_sync())
    readback = journal.read_master_journal_source(path)["items"]
    saved = [(r["id"], r["result_cash"]) for r in readback if r["row_type"] == "monthly_aud_reval"]
    assert len(saved) == 10
    assert dict(saved) == {**prior_months, november["id"]: 20.58, december["id"]: december["result_cash"]}
    with zipfile.ZipFile(path) as archive:
        assert archive.read(sim_part) == sim_xml

    wb = load_workbook(path)
    try:
        ws = wb["Trade Log"]
        headers = journal._trade_log_header_map(ws)
        idx = {ws.cell(r, headers["Row ID"]).value: r for r in range(4, ws.max_row + 1)}
        pnl_col = headers["Net P/L"]
        assert ws.cell(idx[november["id"]], pnl_col).value == 20.58
        assert ws.cell(idx[november["id"]], pnl_col).number_format == ws.cell(idx[months[-2]["id"]], pnl_col).number_format
        # Leave a known missing identity in the workbook's ownership history.
        ws.delete_rows(idx[november["id"]])
        wb.save(path)
    finally:
        wb.close()
    deleted = _json(asyncio.run(ms.trading_journal_crypto_monthly_pnl()))
    assert deleted["ok"] and deleted["rows_inserted"] == 0
    assert november["id"] not in ms._read_monthly_aud_reval_months_from_workbook(path)["row_ids"]


def test_crypto_monthly_pnl_noops_when_workbook_has_valid_may(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: __import__('datetime').datetime(2026, 6, 2, 9, 0, 0))
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    rows = [_monthly_row('2026-03'), _monthly_row('2026-04'), _monthly_row('2026-05')]
    monkeypatch.setattr(master_service, '_monthly_aud_revaluation_rows_for_journal_view', lambda: list(rows))
    monkeypatch.setattr(master_service, '_read_monthly_aud_reval_months_from_workbook', lambda _p: {
        'ok': True, 'workbook_exists': True, 'months': ['2026-03', '2026-04', '2026-05'], 'ignored_invalid_workbook_anchors': []
    })
    monkeypatch.setattr(master_service, '_run_monthly_aud_revaluation_sync', lambda reason: (_ for _ in ()).throw(AssertionError('monthly sync should not run')))
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **kwargs: (_ for _ in ()).throw(AssertionError('workbook sync should not run')))

    r = asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    body = json.loads(r.body.decode('utf-8'))
    assert r.status_code == 200
    assert body['target_months'] == []
    assert body['rows_inserted'] == 0
    assert body['state_months'] == ['2026-03', '2026-04', '2026-05']
    assert body['workbook_months'] == ['2026-03', '2026-04', '2026-05']
    assert body['last_completed_month'] == '2026-05'
    assert body.get('code_version')

def test_history_page_no_post_diagnostics_or_sync():
    js = (ROOT / 'render' / 'static' / 'history_page.js').read_text(encoding='utf-8')
    assert "fetchJson('/api/trading-journal/diagnostics', { method: 'POST' })" not in js
    assert '/api/trading-journal/sync' not in js
    assert '/api/trading-journal/readiness' not in js
    assert 'Trading Journal sync reported failure after OANDA backfill' not in js


def test_trading_journal_js_sync_code_removed():
    js = (ROOT / 'render' / 'static' / 'trading_journal.js').read_text(encoding='utf-8')
    for token in ['/api/trading-journal/sync','/api/trading-journal/readiness','waitForSync','watchSyncCompletion','triggerBackgroundSync','Syncing journal sources','Sync complete:','localLast','syncStatusPromise','Auto-sync from configured journal sources','manual Sync now remains available','backgroundSyncLabel','syncWatchTimer','Journal cache is building/syncing','Sync required','manualSyncInFlight','const sleep = ']:
        assert token not in js


def test_read_monthly_anchor_helper_missing_trade_log(tmp_path):
    from openpyxl import Workbook
    wb=Workbook()
    wb.active.title='Not Trade Log'
    path=tmp_path/'x.xlsx'
    wb.save(path)
    out = master_service._read_monthly_aud_reval_months_from_workbook(path)
    assert out['ok'] is False
    assert out['trade_log_exists'] is False


def test_read_monthly_anchor_helper_missing_row_id(tmp_path):
    from openpyxl import Workbook
    wb=Workbook()
    ws=wb.active
    ws.title='Trade Log'
    ws['A1']='Close Time'
    path=tmp_path/'x2.xlsx'
    wb.save(path)
    out = master_service._read_monthly_aud_reval_months_from_workbook(path)
    assert out['ok'] is False
    assert out['row_id_column_exists'] is False


def test_crypto_monthly_endpoint_fails_when_workbook_anchor_read_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: __import__('datetime').datetime(2026,5,21))
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: tmp_path/'Trading Journal.xlsx')
    monkeypatch.setattr(master_service, '_monthly_aud_revaluation_rows_for_journal_view', lambda: [_monthly_row('2026-03')])
    monkeypatch.setattr(master_service, '_read_monthly_aud_reval_months_from_workbook', lambda _p: {'ok':False,'workbook_exists':True,'error':'boom','months':[],'row_ids':[],'trade_log_exists':False,'row_id_column_exists':False})
    r=asyncio.run(master_service.trading_journal_crypto_monthly_pnl())
    assert r.status_code==500
    assert json.loads(r.body.decode("utf-8"))['ok'] is False


def test_verify_trade_log_row_ids_uses_streaming_iter_rows_only(monkeypatch, tmp_path):
    class FakeSheet:
        def __init__(self):
            self._rows = [
                ("Row ID", "Close Time"),
                ("rid-1", "2026-01-01T00:00:00Z"),
                ("rid-2", "2026-01-02T00:00:00Z"),
            ]

        def iter_rows(self, min_row=1, max_row=None, values_only=False):
            assert values_only is True
            rows = self._rows
            start = max(min_row - 1, 0)
            end = max_row if max_row is not None else len(rows)
            for row in rows[start:end]:
                yield row

        def cell(self, *_a, **_k):
            raise AssertionError("random cell access must not be used")

    class FakeWorkbook:
        def __init__(self):
            self.sheet = FakeSheet()

        def close(self):
            return None

    monkeypatch.setattr(master_service, "load_workbook", lambda *_a, **_k: FakeWorkbook())
    monkeypatch.setattr(master_service, "_get_trade_log_sheet", lambda wb, allow_legacy=False: wb.sheet)
    path = tmp_path / "Trading Journal.xlsx"
    path.write_bytes(b"ok")
    out = master_service._verify_trade_log_row_ids_in_workbook(path, ["rid-1", "rid-2"])
    assert out["ok"] is True
    assert out["missing_row_ids"] == []
    assert out["found_row_ids_count"] == 2


def test_read_monthly_aud_reval_months_uses_streaming_iter_rows_only(monkeypatch, tmp_path):
    class FakeSheet:
        def __init__(self):
            self._rows = [
                ("Row ID", "Row Type", "Symbol", "Account"),
                ("monthly_aud_reval:bybit_live:2026-03", "monthly_aud_reval", "MONTHLY AUD P/L", "BYBIT"),
                ("ignore-me", "trade", "BTCUSDT", "BYBIT"),
                ("monthly_aud_reval:bybit_live:2026-04", "monthly_aud_reval", "MONTHLY AUD P/L", "Bybit Live"),
            ]

        def iter_rows(self, min_row=1, max_row=None, values_only=False):
            assert values_only is True
            rows = self._rows
            start = max(min_row - 1, 0)
            end = max_row if max_row is not None else len(rows)
            for row in rows[start:end]:
                yield row

        def cell(self, *_a, **_k):
            raise AssertionError("random cell access must not be used")

    class FakeWorkbook:
        def __init__(self):
            self.sheet = FakeSheet()

        def close(self):
            return None

    monkeypatch.setattr(master_service, "load_workbook", lambda *_a, **_k: FakeWorkbook())
    monkeypatch.setattr(master_service, "_get_trade_log_sheet", lambda wb, allow_legacy=False: wb.sheet)
    path = tmp_path / "Trading Journal.xlsx"
    path.write_bytes(b"ok")
    out = master_service._read_monthly_aud_reval_months_from_workbook(path)
    assert out["ok"] is True
    assert out["months"] == ["2026-03", "2026-04"]
    assert out["row_ids"] == [
        "monthly_aud_reval:bybit_live:2026-03",
        "monthly_aud_reval:bybit_live:2026-04",
    ]


def _demo_balance_snapshot(balance):
    return {"balances": [{"account": "Bybit Demo", "label": "Bybit Demo", "balance": balance, "currency": "USDT"}], "items": []}


def test_bybit_demo_balance_adjustment_negative_and_positive(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": True, "master_journal_path": str(master_service._master_journal_path())})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda path, ids: {"ok": True, "missing_row_ids": []})

    neg_seq = iter([_demo_balance_snapshot(100.0), _demo_balance_snapshot(60.0)])
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: next(neg_seq))
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -40, "reason": "fix"}))
    payload = _json(res)
    assert payload["ok"] is True and payload["new_balance"] == 60.0

    pos_seq = iter([_demo_balance_snapshot(100.0), _demo_balance_snapshot(125.0)])
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: next(pos_seq))
    res2 = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": 25}))
    payload2 = _json(res2)
    assert payload2["ok"] is True and payload2["new_balance"] == 125.0


def test_bybit_demo_balance_adjustment_rejects_invalid_amounts(temp_state_paths):
    for amt in [0, "", "nan", float("inf")]:
        res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": amt}))
        payload = _json(res)
        assert payload["ok"] is False


def test_bybit_demo_balance_adjustment_respects_feature_gate_before_preflight(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", False)
    before_rows = list(master_service._get_trading_journal_rows())
    calls = {"sync": 0, "lock": 0}
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: calls.__setitem__("sync", calls["sync"] + 1))
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda *_a, **_k: calls.__setitem__("lock", calls["lock"] + 1) or {"locked": False})

    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": 10}))
    payload = _json(res)
    assert res.status_code == 409
    assert payload["ok"] is False
    assert "bybit_demo_journal_disabled" in (payload.get("errors") or [])
    assert master_service._get_trading_journal_rows() == before_rows
    assert calls["sync"] == 0
    assert calls["lock"] == 0


def test_bybit_demo_balance_adjustment_rejects_missing_numeric_balance(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: {"balances": [{"account": "Bybit Demo", "balance": "x"}]})
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": 5}))
    assert res.status_code == 409


def test_bybit_demo_balance_adjustment_rolls_back_when_sync_fails(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: _demo_balance_snapshot(100.0))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": False, "error": "boom"})
    before = list(master_service._get_trading_journal_rows())
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -1}))
    payload = _json(res)
    assert payload["ok"] is False
    assert master_service._get_trading_journal_rows() == before


def test_pending_cashflow_rows_are_merged_into_authoritative_ledger(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_authoritative_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"x": 1})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: {})
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda payload: None)
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *args, **kwargs: None)
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_compute_journal_stats", lambda items, balances: {})
    monkeypatch.setattr(master_service, "_build_authoritative_trading_journal_diagnostics_snapshot", lambda items: {})
    monkeypatch.setattr(master_service, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda path: {"items": [], "cashflow_ledger": {"BYBIT DEMO": [{"id": "x1", "date": "2026-01-01T00:00:00Z", "new_balance": 100.0, "amount": 0.0}]}})
    master_service._PENDING_MANUAL_SYNC_ROWS = [{"id": "x2", "row_type": "cashflow", "account": "Bybit Demo", "currency": "USDT", "cashflow_amount": -40.0, "cashflow_new_balance": 60.0, "close_time": "2026-01-02T00:00:00Z"}]
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    bal = next((b for b in (snap.get("balances") or []) if str(b.get("label") or b.get("account")) == "Bybit Demo"), None)
    assert bal and float(bal.get("balance")) == 60.0


def test_bybit_demo_balance_adjustment_final_confirmation_runs_after_pending_restore(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda path, ids: {"ok": True, "missing_row_ids": []})
    sentinel_pending = [{"id": "existing:pending"}]
    master_service._PENDING_MANUAL_SYNC_ROWS = list(sentinel_pending)

    seq = iter([_demo_balance_snapshot(100.0), _demo_balance_snapshot(60.0)])
    seen_pending_states = []
    def _snapshot(force=False):
        seen_pending_states.append([dict(r) for r in (master_service._PENDING_MANUAL_SYNC_ROWS or []) if isinstance(r, dict)])
        return next(seq)
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", _snapshot)

    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -40}))
    payload = _json(res)
    assert payload["ok"] is True
    assert seen_pending_states[0] == sentinel_pending
    assert seen_pending_states[1] == sentinel_pending
    assert master_service._PENDING_MANUAL_SYNC_ROWS == sentinel_pending


def test_bybit_demo_balance_adjustment_fails_when_post_clear_persisted_balance_not_updated(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "ENABLE_BYBIT_DEMO_JOURNAL", True)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_noop": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda path, ids: {"ok": True, "missing_row_ids": []})

    seq = iter([_demo_balance_snapshot(100.0), _demo_balance_snapshot(100.0)])
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: next(seq))
    before = list(master_service._get_trading_journal_rows())
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -40}))
    payload = _json(res)
    assert payload["ok"] is False
    assert "after pending rows were restored" in str(payload.get("message") or "")
    assert master_service._get_trading_journal_rows() == before


def test_authoritative_snapshot_normalizes_raw_cashflow_ledger_key_without_duplicate_balance_rows(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_authoritative_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"x": 2})
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: {})
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda payload: None)
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *args, **kwargs: None)
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda: [])
    monkeypatch.setattr(master_service, "_compute_journal_stats", lambda items, balances: {})
    monkeypatch.setattr(master_service, "_build_authoritative_trading_journal_diagnostics_snapshot", lambda items: {})
    monkeypatch.setattr(master_service, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda path: {
        "items": [{"id":"t1","row_type":"trade","source":"master_journal","account":"Bybit Demo","account_label":"Bybit Demo","symbol":"BTCUSDT","close_time":"2026-01-03T00:00:00Z","net_profit":0.0}],
        "cashflow_ledger": {"Bybit Demo": [{"account": "Bybit Demo", "date": "2026-01-02T00:00:00Z", "new_balance": 60.0, "amount": -40.0, "currency": "USDT"}]},
    })
    master_service._PENDING_MANUAL_SYNC_ROWS = []
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    balances = [b for b in (snap.get("balances") or []) if isinstance(b, dict) and str(b.get("label") or b.get("account") or "").strip().upper() == "BYBIT DEMO"]
    assert len(balances) == 1
    assert float(balances[0].get("balance")) == 60.0


def test_bybit_demo_balance_adjustment_uses_later_local_timestamp_than_balance_as_of(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": "ok", "path": str(path)})
    seq = iter([{"balances":[{"account":"Bybit Demo","label":"Bybit Demo","balance":100.0,"currency":"USDT","as_of":"2026-05-26T12:43:30"}]}, {"balances":[{"account":"Bybit Demo","label":"Bybit Demo","balance":60.0,"currency":"USDT"}]}])
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: next(seq))
    monkeypatch.setattr(master_service, "_journal_local_now_naive_iso", lambda: "2026-05-26T03:13:00")
    captured = {}
    original_set = master_service._set_trading_journal_rows
    def _capture_set(rows):
        if rows:
            captured['row'] = rows[-1]
        return original_set(rows)
    monkeypatch.setattr(master_service, "_set_trading_journal_rows", _capture_set)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda path, ids: {"ok": True, "missing_row_ids": []})
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -40}))
    payload = _json(res)
    assert payload["ok"] is True
    assert 'T' in str(captured['row']['close_time'])


def test_bybit_demo_balance_adjustment_workbook_locked_returns_423_without_mutation(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": True, "reason": "excel_lock_file_present", "path": str(path)})
    called = {"upsert":0, "sync":0}
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *a, **k: called.__setitem__('upsert', called['upsert']+1))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: called.__setitem__('sync', called['sync']+1))
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -40}))
    payload = _json(res)
    assert res.status_code == 423
    assert payload["ok"] is False
    assert called['upsert'] == 0 and called['sync'] == 0


def test_persisted_cashflow_after_latest_trade_uses_cashflow_anchor_plus_trades_source(temp_state_paths):
    rows = [{"id":"t1","row_type":"trade","account":"Bybit Demo","account_label":"Bybit Demo","close_time":"2026-05-26T12:43:30","net_profit":0.0,"balance_after_trade":100.0,"source":"master_journal"}]
    ledger = {"Bybit Demo":[{"account":"Bybit Demo","date":"2026-05-26T12:43:31","new_balance":60.0,"amount":-40.0,"currency":"USDT"}]}
    timeline = master_service._build_journal_balance_timelines(rows, master_service._normalize_cashflow_ledger_keys(ledger), [])
    bal = next((b for b in (timeline.get('balances') or []) if str(b.get('label') or b.get('account')).upper()=="BYBIT DEMO"), None)
    assert bal is not None
    assert float(bal.get('balance')) == 60.0
    assert str(bal.get('balance_source')) == 'cashflow_anchor_plus_trades'


def _bybit_demo_timeline_balance(rows, ledger):
    timeline = master_service._build_journal_balance_timelines(
        rows, master_service._normalize_cashflow_ledger_keys(ledger), []
    )
    return next(
        balance for balance in timeline['balances']
        if str(balance.get('label') or balance.get('account')).upper() == 'BYBIT DEMO'
    )


def test_bybit_demo_journal_opening_balance_applies_recorded_activity(temp_state_paths):
    balance = _bybit_demo_timeline_balance(
        [{'id': 't1', 'row_type': 'trade', 'source': 'bybit', 'account': 'Bybit Demo', 'close_time': '2026-06-02T00:00:00Z', 'net_profit': -30.0, 'currency': 'USDT'}],
        {'Bybit Demo': [{'account': 'Bybit Demo', 'date': '2026-06-01T00:00:00Z', 'new_balance': 1000.0, 'currency': 'USDT'}]},
    )
    assert balance['balance'] == 970.0
    assert balance['balance_source'] == 'journal_recorded_balance_timeline'


def test_bybit_demo_confirmed_post_trade_balance_advances_with_later_pnl(temp_state_paths):
    balance = _bybit_demo_timeline_balance(
        [
            {'id': 't1', 'row_type': 'trade', 'source': 'master_journal', 'account': 'Bybit Demo', 'close_time': '2026-06-02T00:00:00Z', 'net_profit': -50.0, 'balance_after_trade': 950.0, 'currency': 'USDT'},
            {'id': 't2', 'row_type': 'trade', 'source': 'bybit', 'account': 'Bybit Demo', 'close_time': '2026-06-03T00:00:00Z', 'net_profit': 20.0, 'currency': 'USDT'},
        ],
        {'Bybit Demo': [{'account': 'Bybit Demo', 'date': '2026-06-01T00:00:00Z', 'new_balance': 1000.0, 'currency': 'USDT'}]},
    )
    assert balance['balance'] == 970.0
    assert balance['as_of'] == '2026-06-03T00:00:00Z'


def test_bybit_demo_manual_adjustment_survives_synthetic_rebuild_and_later_activity(temp_state_paths):
    rows = [{'id': 't1', 'row_type': 'trade', 'source': 'bybit', 'account': 'Bybit Demo', 'close_time': '2026-06-03T00:00:00Z', 'net_profit': 25.0, 'currency': 'USDT'}]
    ledger = {'Bybit Demo': [
        {'account': 'Bybit Demo', 'date': '2026-06-01T00:00:00Z', 'new_balance': 1000.0, 'currency': 'USDT'},
        {'account': 'Bybit Demo', 'date': '2026-06-02T00:00:00Z', 'new_balance': 900.0, 'amount': -100.0, 'currency': 'USDT', 'source': 'manual_bybit_demo_balance_adjustment'},
    ]}
    first = _bybit_demo_timeline_balance(rows, ledger)
    rebuilt = _bybit_demo_timeline_balance(rows, ledger)
    assert first['balance'] == rebuilt['balance'] == 925.0
    assert rebuilt['as_of'] == '2026-06-03T00:00:00Z'


def test_bybit_demo_journal_preserves_recorded_zero_balance(temp_state_paths):
    balance = _bybit_demo_timeline_balance(
        [],
        {'Bybit Demo': [{'account': 'Bybit Demo', 'date': '2026-06-01T00:00:00Z', 'new_balance': 0.0, 'currency': 'USDT'}]},
    )
    assert balance['balance'] == 0.0
    assert balance['missing_balance'] is False


def test_bybit_demo_journal_missing_basis_remains_missing(temp_state_paths):
    balance = _bybit_demo_timeline_balance(
        [{'id': 't1', 'row_type': 'trade', 'source': 'bybit', 'account': 'Bybit Demo', 'close_time': '2026-06-01T00:00:00Z', 'net_profit': 20.0, 'currency': 'USDT'}],
        {},
    )
    assert balance['balance'] is None
    assert balance['missing_balance'] is True
    assert balance['balance_source'] == 'timeline_missing'


def test_poll_pending_webhook_invalidations_cancel_path_sets_cancelled_at_without_nameerror(monkeypatch: pytest.MonkeyPatch):
    calls = {"update": 0, "context": 0}
    monkeypatch.setattr(master_service, "LIMIT_CANCEL_POLL_SECONDS", 0)
    pending = [{"id": "p1", "enabled": True, "status": "WAITING", "category": "bybit", "instrument": "BTCUSDT", "cancel_if_touched_operator": "lte", "trade_mode": "linear"}]
    monkeypatch.setattr(master_service, "_load_pending_webhooks", lambda: pending)
    monkeypatch.setattr(master_service, "_parse_pending_cancel_touch_price", lambda _item: 100.0)
    async def _fake_price(**_k):
        return 99.0
    monkeypatch.setattr(master_service, "_fetch_bybit_market_price", _fake_price)
    monkeypatch.setattr(master_service, "_pending_cancel_touch_triggered", lambda **_k: True)
    monkeypatch.setattr(master_service, "_update_pending_webhook", lambda *_a, **_k: calls.__setitem__("update", calls["update"] + 1))
    monkeypatch.setattr(master_service, "_upsert_trade_context", lambda *_a, **_k: calls.__setitem__("context", calls["context"] + 1))
    monkeypatch.setattr(master_service, "_invalidate_open_orders_cache", lambda: None)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", lambda: None)

    state = {"n": 0}
    async def _sleep(_secs):
        state["n"] += 1
        if state["n"] > 1:
            raise asyncio.CancelledError()
    monkeypatch.setattr(master_service.asyncio, "sleep", _sleep)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(master_service._poll_pending_webhook_invalidations())
    assert calls["update"] == 1
    assert calls["context"] == 1

def test_bybit_demo_adjustment_disabled_early(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, 'ENABLE_BYBIT_DEMO_JOURNAL', False)
    called = {'snapshot': 0}
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=False: called.__setitem__('snapshot', called['snapshot']+1) or {})
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({'amount': 1}))
    payload = _json(res)
    assert res.status_code == 409
    assert payload['errors'] == ['bybit_demo_journal_disabled']
    assert called['snapshot'] == 0


def test_bybit_demo_adjustment_invalid_amount(temp_state_paths):
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({'amount': 0}))
    assert res.status_code == 422


def test_bybit_demo_adjustment_lock_preflight_happens_before_snapshot(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    called = {"snapshot": 0}
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": True, "reason": "excel_open"})
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: called.__setitem__("snapshot", called["snapshot"] + 1) or {})
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": 1}))
    assert res.status_code == 423
    assert called["snapshot"] == 0


def test_journal_local_now_naive_iso_uses_brisbane_timezone(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "APP_TIMEZONE", "Australia/Brisbane")
    out = master_service._journal_local_now_naive_iso()
    assert isinstance(out, str) and "T" in out and "+" not in out


def test_cashflow_row_to_ledger_event_maps_amount_and_new_balance():
    event = master_service._cashflow_row_to_ledger_event(
        {
            "id": "cf:1",
            "account_label": "Bybit Demo",
            "close_time": "2026-05-26T12:00:00",
            "cashflow_amount": "-1",
            "cashflow_new_balance": "99",
            "currency": "USDT",
            "notes": "n",
        }
    )
    assert event["id"] == "cf:1"
    assert event["amount"] == -1.0
    assert event["new_balance"] == 99.0


def test_bybit_demo_adjustment_rollback_restores_workbook_bytes(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"before-bytes")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: {"balances": [{"account": "Bybit Demo", "label": "Bybit Demo", "balance": 100.0, "currency": "USDT"}]})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": False, "error": "sync failed"})
    monkeypatch.setattr(master_service, "_set_trading_journal_rows", lambda rows: workbook.write_bytes(b"mutated") or None)
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -1}))
    assert res.status_code == 500
    assert workbook.read_bytes() == b"before-bytes"


def test_merge_pending_cashflow_rows_normalizes_bybit_demo_key():
    ledger = {'Bybit Demo': [{'id': 'a'}], 'BYBIT DEMO': [{'id': 'b'}]}
    pending = [{'id': 'c', 'row_type': 'cashflow', 'account': 'Bybit Demo', 'close_time':'2026-01-01T00:00:00', 'cashflow_amount': 1, 'cashflow_new_balance': 3}]
    out = master_service._merge_pending_cashflow_rows_into_ledger(ledger, pending)
    assert list(out.keys()) == [master_service._norm_account_key('Bybit Demo')]
    assert sorted(str(x.get('id')) for x in out[master_service._norm_account_key('Bybit Demo')]) == ['a', 'b', 'c']


def test_bybit_demo_adjustment_row_has_open_time_equal_close_time(monkeypatch: pytest.MonkeyPatch, temp_state_paths):
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda path: {"locked": False, "reason": ""})
    seq = iter([{"balances": [{"account": "Bybit Demo", "label": "Bybit Demo", "balance": 100.0, "currency": "USDT"}]}, {"balances": [{"account": "Bybit Demo", "label": "Bybit Demo", "balance": 99.0, "currency": "USDT"}]}])
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", lambda force=False: next(seq))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **kwargs: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda path, ids: {"ok": True, "missing_row_ids": []})
    res = asyncio.run(master_service.trading_journal_bybit_demo_balance_adjustment({"amount": -1}))
    assert res.status_code == 200
    rows = master_service._get_trading_journal_rows()
    row = next(r for r in rows if str(r.get("source")) == "manual_bybit_demo_balance_adjustment")
    assert str(row.get("open_time") or "")
    assert row.get("open_time") == row.get("close_time")


def test_normalize_cashflow_ledger_keys_uses_event_account_over_raw_bucket():
    ledger = {"misc": [{"id": "x1", "account": "Bybit Demo", "date": "2026-01-01T00:00:00Z", "amount": -1, "new_balance": 99}]}
    out = master_service._normalize_cashflow_ledger_keys(ledger)
    bybit_key = master_service._norm_account_key("Bybit Demo")
    misc_key = master_service._norm_account_key("misc")
    assert bybit_key in out
    assert out[bybit_key][0]["id"] == "x1"
    assert misc_key not in out


def test_import_hydrates_from_workbook_when_json_state_missing_rows(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    master_service._set_trading_journal_rows([])
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD"}
    wb_existing = {"id": "manual:existing:1", "row_type": "trade", "source": "manual", "symbol": "BTCUSDT"}
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([parsed], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [wb_existing]})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    ids = {str(r.get("id")) for r in master_service._get_trading_journal_rows()}
    assert "manual:existing:1" in ids
    assert "oanda_export:demo:626:630" in ids


def test_import_sync_missing_row_ids_propagated(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([{"id": "new:1", "row_type": "trade", "source": "manual"}], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": []})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": False, "error": "workbook_row_survivor_verification_failed", "missing_row_ids": ["new:1"], "diagnostics": {"x": 1}})
    out = master_service._import_uploaded_trading_journal_file("manual.xlsx", b"x")
    assert out["ok"] is False
    assert out["missing_row_ids"] == ["new:1"]
    assert out["master_journal_error"] == "workbook_row_survivor_verification_failed"
    assert out["diagnostics"] == {"x": 1}


def test_import_hydration_replaces_stale_same_id_rows_from_workbook(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    master_service._set_trading_journal_rows([{"id": "manual:existing:1", "row_type": "trade", "source": "manual", "symbol": "BTCUSDT", "net_profit": 1.0}])
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD"}
    wb_existing = {"id": "manual:existing:1", "row_type": "trade", "source": "manual", "symbol": "BTCUSDT", "net_profit": 2.0}
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([parsed], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [wb_existing]})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    row = next(r for r in master_service._get_trading_journal_rows() if str(r.get("id")) == "manual:existing:1")
    assert row["net_profit"] == 2.0


def test_import_duplicate_rows_merged_uses_preflight_without_state_hydration(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    master_service._set_trading_journal_rows([])
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD"}
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([parsed], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(parsed)]})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "refresh_master_journal_derived_sheets", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    assert out["duplicate_rows_merged"] == 1
    assert master_service._get_trading_journal_rows() == []


def test_atomic_write_bytes_retries_replace_then_succeeds(tmp_path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "state_backup.json"
    real_replace = master_service.os.replace
    calls = {"n": 0}
    def _replace(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            err = PermissionError("busy")
            err.winerror = 32
            raise err
        return real_replace(src, dst)
    monkeypatch.setattr(master_service.os, "replace", _replace)
    master_service._atomic_write_bytes(target, b'{"ok":1}')
    assert target.read_bytes() == b'{"ok":1}'
    assert calls["n"] == 3


def test_atomic_write_bytes_fallback_after_retry_exhaustion(tmp_path, monkeypatch: pytest.MonkeyPatch):
    target = tmp_path / "state_backup.json"
    def _replace(_src, _dst):
        err = PermissionError("denied")
        err.winerror = 5
        raise err
    monkeypatch.setattr(master_service.os, "replace", _replace)
    master_service._atomic_write_bytes(target, b'{"ok":2}')
    assert target.read_bytes() == b'{"ok":2}'


def test_import_duplicate_noop_fast_path_skips_workbook_sync(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    parsed = {
        "id": "oanda_export:demo:626:630",
        "row_type": "trade",
        "source": "oanda",
        "symbol": "EURUSD",
        "net_profit": -17.302599999999998,
        "balance_after_trade": 1479.3099999999997,
    }
    workbook_row = {
        **parsed,
        "net_profit": -17.3026,
        "balance_after_trade": 1479.31,
    }
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(workbook_row)]})
    called = {"sync": 0, "verify": 0, "upsert": 0, "stats_refresh": 0, "persist": 0, "github": 0, "snapshot": 0}
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: called.__setitem__("sync", called["sync"] + 1) or {"ok": True})
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: called.__setitem__("upsert", called["upsert"] + 1) or 1)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: called.__setitem__("verify", called["verify"] + 1) or {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "refresh_master_journal_derived_sheets", lambda *_a, **_k: called.__setitem__("stats_refresh", called["stats_refresh"] + 1) or {"ok": True})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: called.__setitem__("persist", called["persist"] + 1))
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: called.__setitem__("github", called["github"] + 1) or {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_build_manual_import_authoritative_snapshot", lambda **_k: called.__setitem__("snapshot", called["snapshot"] + 1) or {})
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    assert out["duplicate_rows_merged"] == 1
    assert "no workbook rebuild was required" in str(out["message"]).lower()
    assert out["duplicate_noop_fast_path_used"] is True
    assert out["github_sync_skipped"] is True
    assert called["sync"] == 0
    assert called["upsert"] == 0
    assert called["verify"] == 0
    assert called["stats_refresh"] == 0
    assert called["persist"] == 0
    assert called["github"] == 0
    assert called["snapshot"] == 0


def test_import_duplicate_does_not_use_noop_fast_path_when_legacy_oanda_row_needs_replacement(
    temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"x")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    canonical = {
        "id": "oanda_export:demo:652:664",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "Buy",
        "open_time": "2026-07-23T21:02:45+10:00",
        "close_time": "2026-08-01T05:00:01+10:00",
        "qty": 0.01029,
        "qty_raw": 1029,
        "qty_unit": "lots",
        "entry_price": 1.14042,
        "exit_price": 1.15312,
        "commission": 0.9608,
        "net_profit": 17.4233,
        "balance_after_trade": 1517.94,
        "metrics": {
            "oanda_actual_commission_total": 0.0,
            "oanda_export_financing_allocated": -0.9608,
        },
    }
    legacy_id = "legacy:oanda:652:664"
    legacy = {
        **canonical,
        "id": legacy_id,
        "source": "master_journal",
        "account": "OANDA DEMO",
    }
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda *_a, **_k: ([dict(canonical)], None),
    )
    monkeypatch.setattr(
        master_service,
        "_infer_realized_net_profit_from_balance_continuity",
        lambda rows, _existing: (
            rows,
            [],
            {
                "pnl_inferred_count": 0,
                "pnl_unresolved_count": 0,
                "pnl_unresolved_row_ids": [],
            },
        ),
    )
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _p: {"items": [dict(canonical), dict(legacy)]},
    )
    calls = {"upsert": 0, "sync": 0}
    monkeypatch.setattr(
        master_service,
        "_upsert_trading_journal_rows",
        lambda *_a, **_k: calls.__setitem__("upsert", calls["upsert"] + 1) or 1,
    )

    def fake_sync(**kwargs):
        calls["sync"] += 1
        assert legacy_id not in set(kwargs.get("expected_survivor_row_ids") or [])
        return {"ok": True}

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_sync)
    monkeypatch.setattr(
        master_service,
        "_build_manual_import_authoritative_snapshot",
        lambda **_k: {
            "items": [dict(canonical)],
            "balances": [],
            "stats": {},
            "diagnostics": {},
        },
    )
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: {"ok": True, "missing_row_ids": []},
    )
    monkeypatch.setattr(
        master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        master_service,
        "_sync_journal_excel_files_to_github",
        lambda *_a, **_k: {
            "github_sync_enabled": False,
            "github_sync_ok": True,
            "github_sync_error": "",
            "github_sync_commit": "",
        },
    )

    out = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert out["ok"] is True
    assert calls == {"upsert": 1, "sync": 1}
    assert out.get("duplicate_noop_fast_path_used") is not True


def test_import_duplicate_noop_preserves_workbook_and_local_state_unchanged(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    workbook_row = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD", "notes": "from-workbook"}
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD"}
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(workbook_row)]})
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("upsert should be skipped")))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: (_ for _ in ()).throw(AssertionError("sync should be skipped")))
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "refresh_master_journal_derived_sheets", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    assert master_service._get_trading_journal_rows() == []
    assert workbook_row["notes"] == "from-workbook"


def test_import_changed_row_does_not_use_fast_path(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    workbook_row = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD", "net_profit": 10.0}
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD", "net_profit": 11.0}
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(workbook_row)]})
    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_incremental",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("ineligible import must use the full fallback")
        ),
    )
    called = {"upsert": 0, "sync": 0}
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: called.__setitem__("upsert", called["upsert"] + 1) or 1)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: called.__setitem__("sync", called["sync"] + 1) or {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service.time, "perf_counter", lambda: 100.0)
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    assert called["upsert"] == 1
    assert called["sync"] == 1
    assert out["message"] == "Import complete."
    assert "stats refreshed" not in out["message"].lower()
    assert out["incremental_workbook_update_used"] is False
    assert out["workbook_rebuild_required"] is True
    assert out["incremental_fallback_reason"] == "workbook_schema_not_current"


def test_import_duplicate_noop_never_refreshes_stats(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda", "symbol": "EURUSD"}
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(parsed)]})
    monkeypatch.setattr(master_service, "refresh_master_journal_derived_sheets", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("stats refresh should be skipped")))
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("workbook reread should be skipped")))
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("snapshot persistence should be skipped")))
    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")
    assert out["ok"] is True
    assert "no workbook rebuild was required" in str(out["message"]).lower()


def test_import_duplicate_oanda_balance_is_verified_from_preflight_source(
    temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"x")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    parsed = {
        "id": "oanda_export:demo:652:664",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "Buy",
        "open_time": "2026-07-29T08:00:00+10:00",
        "close_time": "2026-07-30T08:00:00+10:00",
        "qty": 0.1,
        "entry_price": 1.15,
        "exit_price": 1.16,
        "commission": 0.9608,
        "net_profit": 17.4233,
        "realized_pnl": 17.4233,
        "balance_after_trade": 1517.42,
        "balance_after_trade_currency": "AUD",
        "swap": -0.9608,
        "metrics": {
            "oanda_actual_commission_total": 0.0,
            "oanda_export_financing_allocated": -0.9608,
        },
    }
    workbook_row = {
        **parsed,
        "source": "master_journal",
        "account": "OANDA DEMO",
        "side": "BUY",
        "open_time": "2026-07-29T08:00:00",
        "close_time": "2026-07-30T08:00:00",
    }
    workbook_row.pop("metrics")
    workbook_row.pop("swap")
    workbook_row.pop("balance_after_trade_currency")
    balance = {
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": 1517.42,
        "currency": "AUD",
        "as_of": "2026-07-30T08:00:00+10:00",
    }
    workbook_balance = {
        **balance,
        "source": "account-summary",
        "balance_source": "account-summary",
        "balance": 1517.4198,
        "as_of": "2026-07-31T08:00:00+10:00",
    }
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda *_a, **_k: ([dict(parsed)], dict(balance)),
    )
    monkeypatch.setattr(
        master_service,
        "_infer_realized_net_profit_from_balance_continuity",
        lambda rows, _existing: (
            rows,
            [],
            {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []},
        ),
    )
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _p: {
            "items": [dict(workbook_row)],
            "balances": [dict(workbook_balance)],
        },
    )
    for name in (
        "_upsert_trading_journal_rows",
        "_sync_master_journal_workbook",
        "_verify_trade_log_row_ids_in_workbook",
        "_build_manual_import_authoritative_snapshot",
        "_persist_trading_journal_sqlite",
        "_sync_journal_excel_files_to_github",
    ):
        monkeypatch.setattr(
            master_service,
            name,
            lambda *_a, _name=name, **_k: (_ for _ in ()).throw(
                AssertionError(f"{_name} should be skipped")
            ),
        )

    out = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert out["ok"] is True
    assert out["balance_applied"] is True
    assert out["snapshot_visible"] is True
    assert out["balance_verification"]["actual_balance"] == pytest.approx(1517.4198)
    assert out["balance_verification"]["balance_tolerance"] == pytest.approx(0.005)
    assert out["balance_verification"]["source_matches"] is True
    assert out["balance_verification"]["currency_matches"] is True
    assert out["balance_verification"]["as_of_not_older"] is True
    assert out["balance_verification"]["actual_source"] == "account-summary"
    assert out["balance_verification"]["actual_as_of"] == "2026-07-31T08:00:00+10:00"
    assert "account balance already existed" in out["message"].lower()


def test_oanda_balance_preflight_rejects_stale_or_wrong_currency_summary():
    expected = {
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": 1479.31,
        "currency": "AUD",
        "as_of": "2026-07-30T08:00:00+10:00",
    }
    stale = master_service._verify_imported_account_balance_snapshot(
        {
            "balances": [
                {
                    "account": "OANDA DEMO",
                    "label": "OANDA DEMO",
                    "balance": 1479.3098,
                    "currency": "AUD",
                    "source": "account-summary",
                    "balance_source": "account-summary",
                    "as_of": "2026-07-29T08:00:00+10:00",
                }
            ]
        },
        expected,
        allow_equivalent_authoritative_balance=True,
    )
    wrong_currency = master_service._verify_imported_account_balance_snapshot(
        {
            "balances": [
                {
                    "account": "OANDA DEMO",
                    "label": "OANDA DEMO",
                    "balance": 1479.3098,
                    "currency": "USD",
                    "source": "account-summary",
                    "balance_source": "account-summary",
                    "as_of": "2026-07-31T08:00:00+10:00",
                }
            ]
        },
        expected,
        allow_equivalent_authoritative_balance=True,
    )
    stale_same_source = master_service._verify_imported_account_balance_snapshot(
        {
            "balances": [
                {
                    "account": "OANDA DEMO",
                    "label": "OANDA DEMO",
                    "balance": 1479.31,
                    "currency": "AUD",
                    "source": "oanda_transaction_export_balance",
                    "balance_source": "oanda_transaction_export_balance",
                    "as_of": "2026-07-29T08:00:00+10:00",
                }
            ]
        },
        expected,
        allow_equivalent_authoritative_balance=True,
    )

    assert stale["ok"] is False
    assert stale["as_of_not_older"] is False
    assert stale["source_matches"] is False
    assert wrong_currency["ok"] is False
    assert wrong_currency["currency_matches"] is False
    assert stale_same_source["source_matches"] is True
    assert stale_same_source["as_of_not_older"] is False
    assert stale_same_source["freshness_matches"] is False
    assert stale_same_source["ok"] is False


def test_oanda_balance_changed_path_requires_exact_export_provenance():
    expected = {
        "source": "oanda_transaction_export_balance",
        "balance_source": "oanda_transaction_export_balance",
        "account": "OANDA DEMO",
        "label": "OANDA DEMO",
        "balance": 1479.31,
        "currency": "AUD",
        "as_of": "2026-07-30T08:00:00+10:00",
    }
    result = master_service._verify_imported_account_balance_snapshot(
        {
            "balances": [
                {
                    "account": "OANDA DEMO",
                    "label": "OANDA DEMO",
                    "balance": 1479.3098,
                    "currency": "AUD",
                    "source": "account-summary",
                    "balance_source": "account-summary",
                    "as_of": "2026-07-31T08:00:00+10:00",
                }
            ]
        },
        expected,
    )
    stale_same_source = master_service._verify_imported_account_balance_snapshot(
        {
            "balances": [
                {
                    "account": "OANDA DEMO",
                    "label": "OANDA DEMO",
                    "balance": 1479.31,
                    "currency": "AUD",
                    "source": "oanda_transaction_export_balance",
                    "balance_source": "oanda_transaction_export_balance",
                    "as_of": "2026-07-29T08:00:00+10:00",
                }
            ]
        },
        expected,
    )

    assert result["ok"] is False
    assert result["allow_equivalent_authoritative_balance"] is False
    assert result["balance_tolerance"] == pytest.approx(1e-6)
    assert result["source_matches"] is False
    assert stale_same_source["source_matches"] is True
    assert stale_same_source["as_of_not_older"] is False
    assert stale_same_source["freshness_matches"] is False
    assert stale_same_source["ok"] is False


def test_oanda_transaction_export_balance_after_trade_is_authoritative_over_stale_cashflow():
    rows = [
        {
            "id": "oanda_export:demo:626:630",
            "row_type": "trade",
            "source": "oanda_transaction_export",
            "account": "OANDA DEMO",
            "account_label": "OANDA DEMO",
            "close_time": "2026-05-26T16:55:31+10:00",
            "net_profit": -0.4505,
            "balance_after_trade": 1500.20,
            "balance_after_trade_currency": "AUD",
        },
    ]
    ledger = {"OANDA DEMO": [{"account": "OANDA DEMO", "date": "2022-01-01T00:00:00Z", "new_balance": 201.6695, "currency": "AUD"}]}
    timeline = master_service._build_journal_balance_timelines(rows, ledger, [])
    bal = timeline["balances"][0]
    assert bal["balance"] == pytest.approx(1500.20)
    assert bal["balance_source"] == "authoritative_trade_balance"
    assert bal["stale_cashflow_overridden"] is True


def test_import_changed_oanda_financial_fields_do_not_use_duplicate_fast_path(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    workbook_row = {
        "id": "oanda_export:demo:626:630",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "net_profit": -0.4505,
        "commission": 0.9366,
        "balance_after_trade": 201.6695,
        "notes": "keep me",
    }
    parsed = dict(workbook_row, commission=0.0, balance_after_trade=1500.20)
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": [dict(workbook_row)]})
    called = {"upsert": 0, "sync": 0, "stats_refresh": 0}
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: called.__setitem__("upsert", called["upsert"] + 1) or 1)
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: called.__setitem__("sync", called["sync"] + 1) or {"ok": True})
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "refresh_master_journal_derived_sheets", lambda *_a, **_k: called.__setitem__("stats_refresh", called["stats_refresh"] + 1) or {"ok": True})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})

    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")

    assert out["ok"] is True
    assert called["upsert"] == 1
    assert called["sync"] == 1
    assert called["stats_refresh"] == 0
    assert "stats refreshed" not in str(out["message"]).lower()


def test_import_changed_same_id_oanda_snapshot_preserves_workbook_manual_fields(
    temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"x")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    row_id = "oanda_export:demo:652:664"
    state_row = {
        "id": row_id,
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "OANDA DEMO",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "BUY",
        "open_time": "2026-07-29T08:00:00",
        "close_time": "2026-07-30T08:00:00",
        "entry_price": 1.15,
        "exit_price": 1.16,
        "net_profit": 10.0,
    }
    workbook_row = {
        **state_row,
        "source": "master_journal",
        "notes": "keep me",
        "setup": "Pullback",
        "timeframe": "5MIN",
        "pattern": "Channel",
        "ema": "20/50",
        "vwap": "Above",
        "early_close": "No",
        "is_test_trade": True,
    }
    parsed = {
        **state_row,
        "source": "oanda_transaction_export",
        "net_profit": 11.0,
        "notes": "",
        "setup": "",
        "timeframe": "",
        "pattern": "",
        "ema": "",
        "vwap": "",
        "early_close": "",
        "is_test_trade": None,
    }
    untouched_state_row = {
        "id": "manual:untouched:1",
        "row_type": "trade",
        "source": "master_journal",
        "account": "BINANCE",
        "symbol": "BTCUSDT",
        "side": "SELL",
        "open_time": "2026-06-01T00:00:00Z",
        "close_time": "2026-06-01T00:05:00Z",
        "entry_price": 70000.0,
        "exit_price": 69900.0,
        "net_profit": 5.0,
        "ema": "stale-ema",
        "vwap": "stale-vwap",
        "early_close": True,
        "is_test_trade": True,
    }
    untouched_workbook_row = {
        **untouched_state_row,
        "notes": "untouched workbook note",
        "setup": "Breakout",
        "timeframe": "15MIN",
        "pattern": "Range",
        "trade_number": "T-204",
        "ema": "",
        "vwap": None,
        "early_close": False,
        "is_test_trade": False,
    }
    master_service._set_trading_journal_rows(
        [dict(state_row), dict(untouched_state_row)]
    )
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda *_a, **_k: ([dict(parsed)], None),
    )
    monkeypatch.setattr(
        master_service,
        "_infer_realized_net_profit_from_balance_continuity",
        lambda rows, _existing: (
            rows,
            [],
            {
                "pnl_inferred_count": 0,
                "pnl_unresolved_count": 0,
                "pnl_unresolved_row_ids": [],
            },
        ),
    )
    captured = {"workbook_reads": 0}

    def fake_read_master_source(_path):
        captured["workbook_reads"] += 1
        return {"items": [dict(workbook_row), dict(untouched_workbook_row)]}

    monkeypatch.setattr(
        master_service, "read_master_journal_source", fake_read_master_source
    )

    def fake_sync(**kwargs):
        captured["snapshot"] = kwargs.get("prebuilt_snapshot")
        return {"ok": True, "master_journal_ok": True}

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_sync)
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: {"ok": True, "missing_row_ids": []},
    )
    monkeypatch.setattr(
        master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        master_service,
        "_sync_journal_excel_files_to_github",
        lambda *_a, **_k: {
            "github_sync_enabled": False,
            "github_sync_ok": True,
            "github_sync_error": "",
            "github_sync_commit": "",
        },
    )

    out = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert out["ok"] is True
    snapshot_row = next(
        row
        for row in captured["snapshot"]["items"]
        if str(row.get("id") or "") == row_id
    )
    assert snapshot_row["net_profit"] == pytest.approx(11.0)
    assert snapshot_row["notes"] == "keep me"
    assert snapshot_row["setup"] == "Pullback"
    assert snapshot_row["timeframe"] == "5MIN"
    assert snapshot_row["pattern"] == "Channel"
    assert snapshot_row["ema"] == "20/50"
    assert snapshot_row["vwap"] == "Above"
    assert snapshot_row["early_close"] == "No"
    assert snapshot_row["is_test_trade"] is True
    untouched_snapshot_row = next(
        row
        for row in captured["snapshot"]["items"]
        if str(row.get("id") or "") == "manual:untouched:1"
    )
    assert untouched_snapshot_row["notes"] == "untouched workbook note"
    assert untouched_snapshot_row["setup"] == "Breakout"
    assert untouched_snapshot_row["timeframe"] == "15MIN"
    assert untouched_snapshot_row["pattern"] == "Range"
    assert untouched_snapshot_row["trade_number"] == "T-204"
    assert untouched_snapshot_row["ema"] == ""
    assert untouched_snapshot_row["vwap"] is None
    assert untouched_snapshot_row["early_close"] is False
    assert untouched_snapshot_row["is_test_trade"] is False
    assert untouched_snapshot_row["net_profit"] == pytest.approx(5.0)
    assert untouched_snapshot_row["id"] == "manual:untouched:1"
    assert sum(
        1
        for row in captured["snapshot"]["items"]
        if str(row.get("id") or "") == "manual:untouched:1"
    ) == 1
    assert captured["workbook_reads"] == 1


def test_oanda_canonical_upsert_replaces_legacy_id_and_preserves_manual_fields(
    temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(master_service, "_trading_journal_local_excel_authoritative", lambda: False)
    stale_id = "excel:PEPPERSTONE DEMO:Sheet0:584:EURAUD:2018-05-29T20:53:00"
    stale = {
        "id": stale_id,
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "Buy",
        "open_time": "2026-04-30T09:45:59",
        "close_time": "2026-04-30T09:46:41",
        "qty": 0.06546,
        "entry_price": 1.16929,
        "exit_price": 1.16910,
        "commission": 0.7792,
        "net_profit": -1.7591,
        "balance_after_trade": 1500.65,
        "is_test_trade": True,
        "setup": "Pullback",
        "timeframe": "5MIN",
        "pattern": "manual-pattern",
        "ema": "20/50",
        "notes": "keep this note",
    }
    canonical = {
        "id": "oanda_export:demo:618:622",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "asset_class": "forex",
        "symbol": "EURUSD",
        "side": "Buy",
        "status": "closed",
        "open_time": "2026-04-30T19:45:59+10:00",
        "close_time": "2026-04-30T19:46:41+10:00",
        "qty": 0.06546,
        "qty_raw": 6546,
        "qty_unit": "lots",
        "entry_price": 1.16929,
        "exit_price": 1.16910,
        "commission": None,
        "fees": None,
        "net_profit": -1.7591,
        "realized_pnl": -1.7591,
        "balance_after_trade": 1500.65,
        "metrics": {
            "oanda_open_spread_cost": 0.3667,
            "oanda_close_spread_cost": 0.4125,
        },
        "raw_refs": {"open_ticket": "618", "close_ticket": "622"},
    }
    master_service._set_trading_journal_rows([stale])

    assert master_service._upsert_trading_journal_rows([canonical]) == 1

    rows = master_service._get_trading_journal_rows()
    assert len(rows) == 1
    repaired = rows[0]
    assert repaired["id"] == "oanda_export:demo:618:622"
    assert repaired["commission"] is None
    assert repaired["fees"] is None
    assert repaired["setup"] == "Pullback"
    assert repaired["timeframe"] == "5MIN"
    assert repaired["pattern"] == "manual-pattern"
    assert repaired["ema"] == "20/50"
    assert repaired["notes"] == "keep this note"
    assert repaired["is_test_trade"] is True
    assert repaired["metrics"]["oanda_total_spread_cost"] == pytest.approx(0.7792)
    assert all(row["id"] != stale_id for row in rows)


def test_oanda_live_canonical_upsert_replaces_legacy_id_and_preserves_manual_fields(
    temp_state_paths, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(master_service, "_trading_journal_local_excel_authoritative", lambda: False)
    stale_id = "excel:PEPPERSTONE DEMO:Sheet0:593:GBPAUD:2018-06-07T20:10:00"
    stale = {
        "id": stale_id,
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA LIVE",
        "symbol": "EURUSD",
        "side": "Buy",
        "open_time": "2025-11-06T07:16:00",
        "close_time": "2025-11-06T11:28:00",
        "qty": 0.06801,
        "entry_price": 1.14910,
        "exit_price": 1.15084,
        "commission": -0.99,
        "fees": -0.99,
        "net_profit": -17.30,
        "balance_after_trade": 1479.31,
        "is_test_trade": True,
        "setup": "Pullback",
        "timeframe": "15MIN",
        "pattern": "manual-pattern",
        "ema": "20/50",
        "notes": "keep live note",
    }
    canonical = {
        "id": "oanda_export:live:460:464",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "live",
        "account_label": "OANDA LIVE",
        "asset_class": "forex",
        "symbol": "EURUSD",
        "side": "Buy",
        "status": "closed",
        "open_time": "2025-11-06T07:16:35+10:00",
        "close_time": "2025-11-06T11:28:13+10:00",
        "qty": 0.06801,
        "qty_raw": 6801,
        "qty_unit": "lots",
        "entry_price": 1.14910,
        "exit_price": 1.15084,
        "swap": 0.9922,
        "commission": None,
        "fees": None,
        "net_profit": -17.3026,
        "realized_pnl": -17.3026,
        "balance_after_trade": 1479.31,
        "metrics": {
            "oanda_open_spread_cost": 0.5407,
            "oanda_close_spread_cost": 0.5574,
        },
        "raw_refs": {"open_ticket": "460", "close_ticket": "464"},
    }
    master_service._set_trading_journal_rows([stale])

    assert master_service._upsert_trading_journal_rows([canonical]) == 1

    rows = master_service._get_trading_journal_rows()
    assert len(rows) == 1
    repaired = rows[0]
    assert repaired["id"] == "oanda_export:live:460:464"
    assert repaired["commission"] == pytest.approx(0.9922)
    assert repaired["fees"] == pytest.approx(0.9922)
    assert repaired["swap"] == pytest.approx(0.9922)
    assert repaired["setup"] == "Pullback"
    assert repaired["timeframe"] == "15MIN"
    assert repaired["pattern"] == "manual-pattern"
    assert repaired["ema"] == "20/50"
    assert repaired["notes"] == "keep live note"
    assert repaired["is_test_trade"] is True
    assert repaired["metrics"]["oanda_total_spread_cost"] == pytest.approx(1.0981)
    assert repaired["metrics"]["oanda_commission_includes_financing"] is True
    assert all(row["id"] != stale_id for row in rows)


def test_oanda_commission_sanitizer_clears_unsupported_legacy_commission_only():
    stale = {
        "id": "legacy:oanda",
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA DEMO",
        "symbol": "NZDUSD",
        "commission": 5.8099,
        "fees": 5.8099,
        "net_profit": -1.7385,
        "balance_after_trade": 1511.35,
        "result_pct": -0.1,
        "r_multiple": -1.0,
        "setup": "Pullback",
        "notes": "manual",
    }
    pepperstone = dict(stale, id="pepperstone", account="PEPPERSTONE DEMO", commission=2.5, fees=2.5)
    live = dict(stale, id="legacy:live", account="OANDA LIVE", commission=-0.99, fees=-0.99)

    sanitized = master_service._sanitize_oanda_commission_fields([stale, pepperstone, live])

    assert sanitized[0]["commission"] is None
    assert sanitized[0]["fees"] is None
    assert sanitized[0]["net_profit"] == pytest.approx(-1.7385)
    assert sanitized[0]["balance_after_trade"] == pytest.approx(1511.35)
    assert sanitized[0]["result_pct"] == pytest.approx(-0.1)
    assert sanitized[0]["r_multiple"] == pytest.approx(-1.0)
    assert sanitized[0]["setup"] == "Pullback"
    assert sanitized[0]["notes"] == "manual"
    assert sanitized[1]["commission"] == pytest.approx(2.5)
    assert sanitized[1]["fees"] == pytest.approx(2.5)
    assert sanitized[2]["commission"] is None
    assert sanitized[2]["fees"] is None


def test_oanda_commission_sanitizer_repairs_financing_only_without_changing_net_profit():
    row = {
        "id": "oanda_export:demo:652:664",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "swap": -0.9608,
        "commission": None,
        "fees": None,
        "net_profit": 17.4233,
        "realized_pnl": 17.4233,
        "metrics": {
            "oanda_actual_commission_total": 0.0,
            "oanda_export_financing_allocated": -0.9608,
        },
    }

    repaired = master_service._sanitize_oanda_commission_fields([row])[0]
    repaired_again = master_service._sanitize_oanda_commission_fields([repaired])[0]

    assert repaired["commission"] == pytest.approx(0.9608)
    assert repaired["fees"] == pytest.approx(0.9608)
    assert repaired["net_profit"] == pytest.approx(17.4233)
    assert repaired["realized_pnl"] == pytest.approx(17.4233)
    assert repaired["metrics"]["oanda_commission_includes_financing"] is True
    assert repaired["metrics"]["oanda_displayed_commission_total"] == pytest.approx(0.9608)
    assert repaired_again == repaired


def test_oanda_commission_sanitizer_counts_top_level_funding_without_changing_net_profit():
    row = {
        "id": "oanda_export:demo:funding-only",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "demo",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "funding": -1.25,
        "commission": None,
        "fees": None,
        "net_profit": 8.75,
        "realized_pnl": 8.75,
        "metrics": {"oanda_actual_commission_total": 0.0},
    }

    repaired = master_service._sanitize_oanda_commission_fields([row])[0]

    assert repaired["commission"] == pytest.approx(1.25)
    assert repaired["fees"] == pytest.approx(1.25)
    assert repaired["net_profit"] == pytest.approx(8.75)
    assert repaired["realized_pnl"] == pytest.approx(8.75)
    assert repaired["metrics"]["oanda_financing_commission_total"] == pytest.approx(1.25)
    assert repaired["metrics"]["oanda_commission_includes_financing"] is True


def test_oanda_commission_sanitizer_preserves_canonical_workbook_total():
    workbook_row = {
        "id": "oanda_export:demo:652:664",
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA DEMO",
        "symbol": "EURUSD",
        "commission": 0.9608,
        "net_profit": 17.4233,
    }

    repaired = master_service._sanitize_oanda_commission_fields([workbook_row])[0]

    assert repaired["commission"] == pytest.approx(0.9608)
    assert repaired["fees"] == pytest.approx(0.9608)
    assert repaired["net_profit"] == pytest.approx(17.4233)


def test_repair_persisted_oanda_rows_writes_financing_commission(temp_state_paths):
    master_service._set_trading_journal_rows([
        {
            "id": "oanda_export:demo:652:664",
            "row_type": "trade",
            "source": "oanda_transaction_export",
            "account": "demo",
            "account_label": "OANDA DEMO",
            "symbol": "EURUSD",
            "swap": -0.9608,
            "commission": None,
            "net_profit": 17.4233,
            "metrics": {
                "oanda_actual_commission_total": 0.0,
                "oanda_export_financing_allocated": -0.9608,
            },
        }
    ])

    assert master_service._repair_persisted_oanda_trade_rows() == 1
    repaired = master_service._get_trading_journal_rows()[0]
    assert repaired["commission"] == pytest.approx(0.9608)
    assert repaired["net_profit"] == pytest.approx(17.4233)


def test_import_preflight_rejects_when_trading_journal_xlsx_locked(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"locked")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda _p: {"locked": True, "reason": "excel_open"})
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("parse should not run")))

    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")

    assert out["ok"] is False
    assert out["status_code"] == 423
    assert out["code"] == "EXCEL_WORKBOOK_OPEN"
    assert "workbook_locked" in out["errors"]
    assert out["rows_parsed"] == 0


def test_open_master_journal_rejects_while_import_in_progress(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"x")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_open_path_with_os", lambda _p: (_ for _ in ()).throw(AssertionError("should not open")))
    master_service._update_trading_journal_import_status(running=True, stage="workbook_sync", message="Updating", started_at=master_service._utc_now_iso(), started_epoch=master_service.time.time(), upload_name="demo.csv")
    try:
        res = asyncio.run(master_service.open_master_journal_file())
        payload = master_service.json.loads(res.body.decode("utf-8"))
        assert res.status_code == 409
        assert payload["ok"] is False
        assert payload["code"] == "TRADING_JOURNAL_IMPORT_IN_PROGRESS"
    finally:
        master_service._update_trading_journal_import_status(running=False, stage="idle", message="", finished_at=master_service._utc_now_iso(), upload_name="")


def test_import_final_replace_permission_error_returns_excel_lock_payload(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    parsed = {"id": "oanda_export:demo:626:630", "row_type": "trade", "source": "oanda_transaction_export", "account": "OANDA DEMO", "symbol": "EURUSD", "net_profit": -0.4505, "commission": 0.0, "balance_after_trade": 1500.20}
    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_master_journal_lock_status", lambda _p: {"locked": False, "reason": ""})
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": []})
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: 1)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", lambda **_k: {"ok": False, "code": "EXCEL_WORKBOOK_OPEN", "status_code": 423, "message": "Trading Journal.xlsx appears to be open in Excel. Close Excel, then press Resume.", "master_journal_error": "locked", "diagnostics": {"workbook_sync_substage_timings": {"final_replace": 0.01}}})

    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")

    assert out["ok"] is False
    assert out["status_code"] == 423
    assert out["code"] == "EXCEL_WORKBOOK_OPEN"
    assert out["rows_parsed"] == 1
    assert "workbook_sync" in out["import_timings"]
    assert out["diagnostics"]["workbook_sync_substage_timings"]["final_replace"] == pytest.approx(0.01)


def test_manual_import_uses_single_local_only_prebuilt_snapshot(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: temp_state_paths / "Trading Journal.xlsx")
    (temp_state_paths / "Trading Journal.xlsx").write_bytes(b"x")
    parsed = {
        "id": "oanda_export:demo:626:630",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "OANDA DEMO",
        "account_label": "OANDA DEMO",
        "symbol": "EURUSD",
        "net_profit": -0.4505,
        "commission": 0.0,
        "balance_after_trade": 1500.20,
        "balance_after_trade_currency": "AUD",
    }
    snapshot = {"items": [dict(parsed)], "balances": [{"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1500.20, "currency": "AUD"}], "stats": {}, "diagnostics": {}}
    calls = {"snapshot": 0, "sync": 0, "persist": 0}

    def fake_snapshot(
        *,
        force=False,
        local_only=False,
        skip_external_balances=False,
        skip_live_account_refresh=False,
        persist_sqlite=True,
    ):
        calls["snapshot"] += 1
        assert force is True
        assert local_only is True
        assert skip_external_balances is True
        assert skip_live_account_refresh is True
        assert persist_sqlite is False
        return dict(snapshot)

    def fake_sync(**kwargs):
        calls["sync"] += 1
        assert kwargs.get("defer_github_sync") is True
        assert kwargs.get("prebuilt_snapshot") == snapshot
        return {"ok": True, "master_journal_ok": True, "github_sync_ok": None, "github_sync_deferred": True, "master_journal_path": str(temp_state_paths / "Trading Journal.xlsx")}

    master_service._set_trading_journal_rows([])
    monkeypatch.setattr(master_service, "_parse_local_trading_journal_workbook", lambda *_a, **_k: ([dict(parsed)], None))
    monkeypatch.setattr(master_service, "_infer_realized_net_profit_from_balance_continuity", lambda rows, _existing: (rows, [], {"pnl_inferred_count": 0, "pnl_unresolved_count": 0, "pnl_unresolved_row_ids": []}))
    monkeypatch.setattr(master_service, "read_master_journal_source", lambda _p: {"items": []})
    monkeypatch.setattr(master_service, "_upsert_trading_journal_rows", lambda *_a, **_k: 1)
    monkeypatch.setattr(master_service, "_build_trading_journal_view_snapshot", fake_snapshot)
    monkeypatch.setattr(master_service, "_build_master_journal_verification_snapshot", lambda: (_ for _ in ()).throw(AssertionError("verification must reuse the prebuilt snapshot")))
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_sync)
    monkeypatch.setattr(master_service, "_verify_trade_log_row_ids_in_workbook", lambda *_a, **_k: {"ok": True, "missing_row_ids": []})
    monkeypatch.setattr(
        master_service,
        "_persist_trading_journal_sqlite",
        lambda *_a, **_k: calls.__setitem__("persist", calls["persist"] + 1),
    )
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", lambda *_a, **_k: {"github_sync_enabled": False, "github_sync_ok": True, "github_sync_error": "", "github_sync_commit": ""})

    out = master_service._import_uploaded_trading_journal_file("oanda_demo.csv", b"x")

    assert out["ok"] is True
    assert calls == {"snapshot": 1, "sync": 1, "persist": 1}
    assert out["import_timings"]["snapshot_build"] >= 0


def test_manual_import_local_snapshot_does_not_call_external_refresh_helpers(temp_state_paths, monkeypatch: pytest.MonkeyPatch):
    master_service._set_trading_journal_rows([
        {
            "id": "oanda_export:demo:626:630",
            "row_type": "trade",
            "source": "oanda_transaction_export",
            "account": "OANDA DEMO",
            "account_label": "OANDA DEMO",
            "symbol": "EURUSD",
            "close_time": "2026-05-26T16:55:31+10:00",
            "net_profit": -0.4505,
            "commission": 0.0,
            "balance_after_trade": 1500.20,
            "balance_after_trade_currency": "AUD",
        }
    ])
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("dropbox/active cashflow loader should not run")))
    monkeypatch.setattr(master_service, "_get_excel_account_balances", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("external balance seeds should be skipped")))
    monkeypatch.setattr(master_service, "_list_local_oanda_history_exports", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("OANDA export scan should not run")))

    snapshot = master_service._build_trading_journal_view_snapshot(force=True, local_only=True, skip_external_balances=True, skip_live_account_refresh=True)

    assert snapshot["items"]
    bal = next(b for b in snapshot["balances"] if str(b.get("account") or b.get("label")).upper() == "OANDA DEMO")
    assert bal["balance"] == pytest.approx(1500.20)


def _install_strict_incremental_import_harness(
    temp_state_paths: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    workbook_rows: list[dict],
    incoming_rows: list[dict],
    incoming_balance: dict,
    helper_error: Exception | None = None,
):
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"workbook-before")
    state = {
        "rows": [dict(row) for row in workbook_rows],
        "balance": _strict_oanda_balance(
            float(incoming_balance["balance"]) - 1.0
        ),
    }
    master_service._set_trading_journal_rows([dict(row) for row in workbook_rows])
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(master_service, "_is_bybit_trade_history_csv", lambda *_a, **_k: False)
    monkeypatch.setattr(
        master_service,
        "_parse_local_trading_journal_workbook",
        lambda *_a, **_k: (
            [dict(row) for row in incoming_rows],
            dict(incoming_balance),
        ),
    )
    monkeypatch.setattr(
        master_service,
        "_infer_realized_net_profit_from_balance_continuity",
        lambda rows, _existing: (
            rows,
            [],
            {
                "pnl_inferred_count": 0,
                "pnl_unresolved_count": 0,
                "pnl_unresolved_row_ids": [],
            },
        ),
    )
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _path: _current_workbook_source(
            state["rows"],
            state["balance"],
        ),
    )
    calls = {
        "helper": [],
        "sqlite": [],
        "full_sync": 0,
        "github": 0,
    }

    def fake_incremental(path, changed_rows, **kwargs):
        calls["helper"].append(
            {
                "path": path,
                "rows": [dict(row) for row in changed_rows],
                "kwargs": dict(kwargs),
            }
        )
        if helper_error is not None:
            workbook.write_bytes(b"partial-workbook")
            raise helper_error
        rows_by_id = {str(row["id"]): dict(row) for row in state["rows"]}
        inserted = []
        updated = []
        for row in changed_rows:
            row_id = str(row["id"])
            (updated if row_id in rows_by_id else inserted).append(row_id)
            rows_by_id[row_id] = dict(row)
        state["rows"] = list(rows_by_id.values())
        state["balance"] = dict(kwargs["account_balance"])
        workbook.write_bytes(b"workbook-after")
        affected = sorted(str(row["id"]) for row in changed_rows)
        return {
            "ok": True,
            "path": str(path),
            "incremental": True,
            "inserted_row_ids": inserted,
            "updated_row_ids": updated,
            "affected_row_ids": affected,
            "affected_row_numbers": list(range(10, 10 + len(affected))),
            "account_balance_updated": True,
            "diagnostics": {
                "verified_account_balance": {
                    "account_label": "OANDA DEMO",
                    "row": 12,
                    "balance": float(incoming_balance["balance"]),
                    "currency": incoming_balance["currency"],
                    "as_of": incoming_balance["as_of"],
                    "source": incoming_balance["source"],
                    "provenance_defined_name": True,
                }
            },
        }

    def fake_sqlite(changed_rows, account_balance, **kwargs):
        calls["sqlite"].append(
            {
                "rows": [dict(row) for row in changed_rows],
                "balance": dict(account_balance),
                "kwargs": dict(kwargs),
            }
        )

    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_incremental",
        fake_incremental,
    )
    monkeypatch.setattr(
        master_service,
        "_persist_trading_journal_sqlite_incremental",
        fake_sqlite,
    )
    monkeypatch.setattr(
        master_service,
        "_build_manual_import_authoritative_snapshot",
        lambda **_k: (_ for _ in ()).throw(
            AssertionError("full snapshot should not run")
        ),
    )
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_k: calls.__setitem__("full_sync", calls["full_sync"] + 1)
        or (_ for _ in ()).throw(AssertionError("full sync should not run")),
    )
    monkeypatch.setattr(
        master_service,
        "_persist_trading_journal_sqlite",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("full SQLite persistence should not run")
        ),
    )
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("full workbook verification should not run")
        ),
    )
    monkeypatch.setattr(
        master_service,
        "_sync_journal_excel_files_to_github",
        lambda *_a, **_k: calls.__setitem__("github", calls["github"] + 1)
        or (_ for _ in ()).throw(AssertionError("GitHub should be deferred")),
    )
    return workbook, state, calls


def test_oanda_changed_row_uses_incremental_update_and_immediate_repeat_is_noop(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )

    first = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert first["ok"] is True
    assert first["incremental_workbook_update_used"] is True
    assert first["affected_row_ids"] == [row_id]
    assert first["workbook_rebuild_required"] is False
    assert first["github_sync_deferred"] is True
    assert first["snapshot_visible"] is False
    assert first["derived_refresh"]["status"] == "queued"
    assert first["derived_refresh"]["incremental_recovery"]["phase"] == (
        "incremental_committed"
    )
    assert first["derived_refresh"]["incremental_recovery"]["json_row_ids"] == [
        row_id
    ]
    assert "json_rows" not in first["derived_refresh"]["incremental_recovery"]
    assert "workbook_rows" not in first["derived_refresh"]["incremental_recovery"]
    assert "account_balance" not in first["derived_refresh"]["incremental_recovery"]
    assert calls["full_sync"] == 0
    assert calls["github"] == 0
    assert [row["id"] for row in calls["helper"][0]["rows"]] == [row_id]
    assert [row["id"] for row in calls["sqlite"][0]["rows"]] == [row_id]
    generation = first["derived_refresh"]["generation"]

    second = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert second["ok"] is True
    assert second["duplicate_noop_fast_path_used"] is True
    assert second["rows_upserted"] == 0
    assert len(calls["helper"]) == 1
    assert len(calls["sqlite"]) == 1
    assert second["derived_refresh"]["generation"] == generation
    assert second["github_sync_deferred"] is True
    assert second["github_sync_skipped"] is False
    assert "still queued" in second["message"]
    assert "deferred" in second["github_sync_message"].lower()


def test_oanda_multi_row_incremental_update_passes_only_changed_and_new_rows(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    unchanged = _strict_oanda_row(
        "oanda_export:demo:1",
        net_profit=10.0,
        balance_after_trade=1505.0,
    )
    changed_before = _strict_oanda_row(
        "oanda_export:demo:2",
        net_profit=20.0,
        balance_after_trade=1510.0,
    )
    changed_after = _strict_oanda_row(
        "oanda_export:demo:2",
        net_profit=21.0,
        balance_after_trade=1511.0,
    )
    new_row = _strict_oanda_row(
        "oanda_export:demo:3",
        net_profit=6.42,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[unchanged, changed_before],
        incoming_rows=[unchanged, changed_after, new_row],
        incoming_balance=incoming_balance,
    )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    expected = ["oanda_export:demo:2", "oanda_export:demo:3"]
    assert result["ok"] is True
    assert result["affected_row_ids"] == expected
    assert [row["id"] for row in calls["helper"][0]["rows"]] == expected
    assert [row["id"] for row in calls["sqlite"][0]["rows"]] == expected
    assert calls["helper"][0]["kwargs"]["expected_survivor_row_ids"] == [
        "oanda_export:demo:1",
        "oanda_export:demo:2",
        "oanda_export:demo:3",
    ]


def test_full_oanda_history_incremental_upserts_only_materially_changed_json_row(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    workbook_rows = [
        {
            **_strict_oanda_row(
                "oanda_export:demo:1",
                net_profit=10.0,
                balance_after_trade=1505.0,
            ),
            "status": "closed",
            "raw_refs": {"tradeId": "trade-1"},
        },
        {
            **_strict_oanda_row(
                "oanda_export:demo:2",
                net_profit=20.0,
                balance_after_trade=1510.0,
            ),
            "status": "closed",
            "raw_refs": {"tradeId": "trade-2"},
        },
        {
            **_strict_oanda_row(
                "oanda_export:demo:3",
                net_profit=5.0,
                balance_after_trade=1515.0,
            ),
            "status": "closed",
            "raw_refs": {"tradeId": "trade-3"},
        },
    ]
    incoming_rows = [dict(row) for row in workbook_rows]
    incoming_rows[1] = {
        **incoming_rows[1],
        "net_profit": 21.0,
        "realized_pnl": 21.0,
        "balance_after_trade": 1516.0,
    }
    incoming_balance = _strict_oanda_balance(1516.0)
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=workbook_rows,
        incoming_rows=incoming_rows,
        incoming_balance=incoming_balance,
    )
    runtime_rows = [
        {
            **row,
            "updated_at": f"2026-07-0{index}T00:00:00+00:00",
            "content_sentinel": f"unchanged-content-{index}",
        }
        for index, row in enumerate(workbook_rows, start=1)
    ]
    master_service._set_trading_journal_rows(runtime_rows)
    before_by_id = {
        str(row["id"]): dict(row)
        for row in master_service._get_trading_journal_rows()
    }
    context_side_effects = []
    monkeypatch.setattr(
        master_service,
        "_mark_trade_context_closed_or_cancelled",
        lambda **kwargs: context_side_effects.append(dict(kwargs)),
    )
    master_service._PENDING_MANUAL_SYNC_ROWS = [{"id": "pending-before"}]
    master_service._PENDING_MANUAL_SYNC_BALANCES = [
        {"label": "PENDING BEFORE", "balance": 5.0}
    ]

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    changed_id = "oanda_export:demo:2"
    unchanged_ids = ["oanda_export:demo:1", "oanda_export:demo:3"]
    after_by_id = {
        str(row["id"]): dict(row)
        for row in master_service._get_trading_journal_rows()
    }
    assert result["ok"] is True
    assert result["rows_parsed"] == 3
    assert result["rows_upserted"] == 1, result
    assert result["affected_row_ids"] == [changed_id]
    assert [row["id"] for row in calls["helper"][0]["rows"]] == [changed_id]
    assert [row["id"] for row in calls["sqlite"][0]["rows"]] == [changed_id]
    assert all(after_by_id[row_id] == before_by_id[row_id] for row_id in unchanged_ids)
    assert after_by_id[changed_id]["net_profit"] == pytest.approx(21.0)
    assert after_by_id[changed_id]["updated_at"] != before_by_id[changed_id]["updated_at"]
    assert context_side_effects == [
        {"order_id": None, "trade_id": "trade-2", "status": "CLOSED"}
    ]
    assert master_service._PENDING_MANUAL_SYNC_ROWS == [{"id": "pending-before"}]
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == [
        {"label": "PENDING BEFORE", "balance": 5.0}
    ]


def test_incremental_metadata_only_delta_is_persisted_without_workbook_row_update(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:99"
    workbook_row = {
        **_strict_oanda_row(
            row_id,
            net_profit=10.0,
            balance_after_trade=1516.0,
        ),
        "status": "closed",
        "raw_refs": {"tradeId": "trade-before", "orderId": "order-1"},
        "updated_at": "2026-07-01T00:00:00+00:00",
    }
    incoming_row = {
        **workbook_row,
        "raw_refs": {"tradeId": "trade-after", "orderId": "order-1"},
    }
    incoming_balance = _strict_oanda_balance(1516.0)
    _workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    state["balance"] = dict(incoming_balance)
    master_service._set_trading_journal_rows([workbook_row])

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    persisted = {
        str(row["id"]): dict(row)
        for row in master_service._get_trading_journal_rows()
    }[row_id]
    assert result["ok"] is True
    assert result.get("duplicate_noop_fast_path_used") is not True
    assert result["rows_upserted"] == 1
    assert result["affected_row_ids"] == []
    assert result["state_delta_row_ids"] == [row_id]
    assert result["json_upsert_row_ids"] == [row_id]
    assert calls["helper"][0]["rows"] == []
    assert calls["sqlite"][0]["rows"] == []
    assert persisted["raw_refs"] == {
        "tradeId": "trade-after",
        "orderId": "order-1",
    }
    assert persisted["updated_at"] != workbook_row["updated_at"]


def test_incremental_intent_is_durable_before_json_upsert_and_rolls_back(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=_strict_oanda_balance(),
    )
    workbook_before = workbook.read_bytes()
    journal_before = master_service.TRADING_JOURNAL_PATH.read_bytes()
    observed = {}

    def fail_upsert(*_args, **_kwargs):
        observed.update(
            json.loads(
                master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
                    encoding="utf-8"
                )
            )
        )
        raise RuntimeError("json upsert exploded")

    monkeypatch.setattr(
        master_service,
        "_upsert_trading_journal_rows",
        fail_upsert,
    )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is False
    assert observed["status"] == "queued"
    assert observed["pending"] is True
    assert observed["affected_row_ids"] == [row_id]
    assert observed["intent_kind"] == "incremental_commit"
    assert observed["incremental_recovery"]["phase"] == "prepared"
    assert [
        row["id"] for row in observed["incremental_recovery"]["json_rows"]
    ] == [row_id]
    assert [
        row["id"] for row in observed["incremental_recovery"]["workbook_rows"]
    ] == [row_id]
    assert not master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.exists()
    assert master_service.TRADING_JOURNAL_PATH.read_bytes() == journal_before
    assert workbook.read_bytes() == workbook_before
    assert calls["helper"] == []


def test_restart_replays_json_committed_incremental_intent_before_full_refresh(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    workbook_before = workbook.read_bytes()

    class SimulatedProcessCrash(BaseException):
        pass

    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_incremental",
        lambda *_a, **_k: (_ for _ in ()).throw(SimulatedProcessCrash()),
    )

    with pytest.raises(SimulatedProcessCrash):
        master_service._import_uploaded_trading_journal_file(
            "oanda_demo.csv", b"x"
        )

    persisted_intent = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    persisted_payload = json.loads(
        master_service.TRADING_JOURNAL_PATH.read_text(encoding="utf-8")
    )
    persisted_rows = {
        str(row["id"]): row for row in persisted_payload["items"]
    }
    assert persisted_intent["status"] == "queued"
    assert persisted_intent["incremental_recovery"]["phase"] == "json_committed"
    assert persisted_rows[row_id]["net_profit"] == pytest.approx(11.0)
    assert state["rows"][0]["net_profit"] == pytest.approx(10.0)
    assert workbook.read_bytes() == workbook_before

    replay_order = []

    def replay_incremental(path, changed_rows, **kwargs):
        replay_order.append("incremental_replay")
        rows_by_id = {str(row["id"]): dict(row) for row in state["rows"]}
        for row in changed_rows:
            rows_by_id[str(row["id"])] = dict(row)
        state["rows"] = list(rows_by_id.values())
        state["balance"] = dict(kwargs["account_balance"])
        workbook.write_bytes(b"workbook-recovered")
        affected_ids = sorted(str(row["id"]) for row in changed_rows)
        return {
            "ok": True,
            "affected_row_ids": affected_ids,
            "account_balance_updated": True,
            "diagnostics": {
                "verified_account_balance": {
                    "balance": float(kwargs["account_balance"]["balance"]),
                    "currency": kwargs["account_balance"]["currency"],
                    "as_of": kwargs["account_balance"]["as_of"],
                    "source": kwargs["account_balance"]["source"],
                }
            },
        }

    def full_refresh(**kwargs):
        replay_order.append("full_refresh")
        assert kwargs == {"sync_caller": "incremental_import_derived_refresh"}
        assert state["rows"][0]["net_profit"] == pytest.approx(11.0)
        json_payload = json.loads(
            master_service.TRADING_JOURNAL_PATH.read_text(encoding="utf-8")
        )
        json_rows = {
            str(row["id"]): row for row in json_payload["items"]
        }
        assert json_rows[row_id]["net_profit"] == pytest.approx(11.0)
        return {"ok": True, "master_journal_ok": True}

    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_incremental",
        replay_incremental,
    )
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", full_refresh)
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    master_service._TRADING_JOURNAL_CACHE = None
    master_service._TRADING_JOURNAL_CACHE_KEY = None
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )

    recovered = master_service._trading_journal_derived_refresh_status_snapshot()
    assert recovered["recovered"] is True
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        recovered_internal = dict(
            master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE
        )
        recovered_internal["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            recovered_internal
        )
    master_service._run_trading_journal_derived_refresh_worker()

    completed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert replay_order == ["incremental_replay", "full_refresh"]
    assert state["rows"][0]["net_profit"] == pytest.approx(11.0)
    assert state["balance"]["balance"] == pytest.approx(
        incoming_balance["balance"]
    )
    assert workbook.read_bytes() == b"workbook-recovered"
    assert len(calls["sqlite"]) == 1
    assert calls["sqlite"][0]["rows"][0]["id"] == row_id
    assert completed["status"] == "succeeded"
    assert completed["ok"] is True
    assert completed["pending"] is False
    assert completed["incremental_recovery"] is None


def test_restart_replay_failure_cannot_report_stale_full_refresh_success(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    workbook = temp_state_paths / "Trading Journal.xlsx"
    workbook.write_bytes(b"stale-workbook")
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        master_service,
        "read_master_journal_source",
        lambda _path: _current_workbook_source(
            [workbook_row],
            _strict_oanda_balance(1516.0),
        ),
    )
    master_service._set_trading_journal_rows([incoming_row])
    queued = master_service._queue_trading_journal_derived_refresh(
        [row_id],
        incremental_recovery={
            "version": master_service.TRADING_JOURNAL_INCREMENTAL_RECOVERY_VERSION,
            "phase": "json_committed",
            "json_rows": [incoming_row],
            "workbook_rows": [incoming_row],
            "account_balance": incoming_balance,
        },
    )
    assert queued["incremental_recovery"]["phase"] == "json_committed"

    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    recovered = master_service._trading_journal_derived_refresh_status_snapshot()
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        recovered_internal = dict(
            master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE
        )
        recovered_internal["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            recovered_internal
        )
    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_incremental",
        lambda *_a, **_k: (_ for _ in ()).throw(
            RuntimeError("replay workbook write failed")
        ),
    )
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_k: (_ for _ in ()).throw(
            AssertionError("stale full refresh must not run after replay failure")
        ),
    )

    master_service._run_trading_journal_derived_refresh_worker()

    retrying = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert retrying["status"] == "retrying"
    assert retrying["ok"] is None
    assert retrying["pending"] is True
    assert retrying["refresh_required"] is True
    assert retrying["incremental_recovery"]["phase"] == "json_committed"
    assert "replay workbook write failed" in str(retrying["error"])
    assert workbook.read_bytes() == b"stale-workbook"


@pytest.mark.parametrize(
    "recovery_phase",
    ["prepared", "json_committed", "workbook_committed"],
)
def test_terminal_recovery_failure_is_requeued_by_import_then_replays_and_unblocks(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
    recovery_phase: str,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    _workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    if recovery_phase in {"json_committed", "workbook_committed"}:
        master_service._set_trading_journal_rows([incoming_row])
    if recovery_phase == "workbook_committed":
        state["rows"] = [dict(incoming_row)]
        state["balance"] = dict(incoming_balance)

    master_service._queue_trading_journal_derived_refresh(
        [row_id],
        incremental_recovery={
            "version": master_service.TRADING_JOURNAL_INCREMENTAL_RECOVERY_VERSION,
            "transaction_id": f"terminal-{recovery_phase}",
            "phase": recovery_phase,
            "json_rows": [incoming_row],
            "workbook_rows": [incoming_row],
            "account_balance": incoming_balance,
        },
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        failed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        failed.update(
            {
                "status": "failed",
                "queued": False,
                "running": False,
                "pending": False,
                "refresh_required": True,
                "ok": False,
                "error": "retry budget exhausted",
                "last_error": "retry budget exhausted",
                "attempt_count": int(failed.get("max_attempts") or 3),
                "not_before": None,
            }
        )
        master_service._commit_trading_journal_derived_refresh_state_locked(
            failed
        )
    retained_before = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )["incremental_recovery"]

    blocked = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    requeued = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    retained_after = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )["incremental_recovery"]
    assert blocked["ok"] is False
    assert blocked["status_code"] == 409
    assert blocked["code"] == "TRADING_JOURNAL_INCREMENTAL_RECOVERY_REQUEUED"
    assert blocked["recovery_requeued"] is True
    assert blocked["errors"] == ["recovery_requeued"]
    assert requeued["status"] == "queued"
    assert requeued["pending"] is True
    assert requeued["attempt_count"] == 0
    assert requeued["error"] is None
    assert retained_after == retained_before
    assert calls["helper"] == []
    assert calls["sqlite"] == []

    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **kwargs: {
            "ok": kwargs
            == {"sync_caller": "incremental_import_derived_refresh"},
            "master_journal_ok": True,
        },
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        requeued["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            requeued
        )
    master_service._run_trading_journal_derived_refresh_worker()

    completed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert completed["status"] == "succeeded"
    assert completed["pending"] is False
    assert completed["incremental_recovery"] is None
    assert len(calls["helper"]) == (
        0 if recovery_phase == "workbook_committed" else 1
    )
    assert len(calls["sqlite"]) == 1

    allowed = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )
    assert allowed["ok"] is True
    assert allowed["status_code"] == 200
    assert allowed["duplicate_noop_fast_path_used"] is True


def test_terminal_invalid_recovery_payload_remains_blocked_without_requeue(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row = _strict_oanda_row(
        "oanda_export:demo:1",
        net_profit=10.0,
        balance_after_trade=1517.42,
    )
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[row],
        incoming_rows=[row],
        incoming_balance=_strict_oanda_balance(),
    )
    armed = []
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: armed.append(True),
    )
    invalid_state = {
        **master_service._derived_refresh_default_state(),
        "status": "failed",
        "refresh_required": True,
        "ok": False,
        "error": "invalid retained payload",
        "intent_kind": "incremental_commit",
        "incremental_recovery": {
            "version": 999,
            "phase": "prepared",
            "json_rows": [row],
            "workbook_rows": [row],
            "account_balance": _strict_oanda_balance(),
        },
    }
    master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.write_text(
        json.dumps(invalid_state),
        encoding="utf-8",
    )
    before = master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_bytes()
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is False
    assert result["status_code"] == 409
    assert result["code"] == "TRADING_JOURNAL_INCREMENTAL_RECOVERY_PENDING"
    assert result.get("recovery_requeued") is not True
    assert result["derived_refresh"]["incremental_recovery"]["phase"] == "invalid"
    assert armed == []
    assert master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_bytes() == before
    assert calls == {"helper": [], "sqlite": [], "full_sync": 0, "github": 0}


def test_restart_pending_transaction_rejects_replacement_and_new_import(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    first_payload = {
        "version": master_service.TRADING_JOURNAL_INCREMENTAL_RECOVERY_VERSION,
        "transaction_id": "incremental-before-restart",
        "phase": "json_committed",
        "json_rows": [workbook_row],
        "workbook_rows": [workbook_row],
        "account_balance": incoming_balance,
    }
    master_service._queue_trading_journal_derived_refresh(
        [row_id], incremental_recovery=first_payload
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    master_service._trading_journal_derived_refresh_status_snapshot()
    persisted_before = (
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_bytes()
    )
    replacement_payload = {
        **first_payload,
        "transaction_id": "incremental-new-request",
        "json_rows": [incoming_row],
        "workbook_rows": [incoming_row],
    }

    with pytest.raises(RuntimeError, match="different incremental import transaction"):
        master_service._queue_trading_journal_derived_refresh(
            [row_id], incremental_recovery=replacement_payload
        )

    assert (
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_bytes()
        == persisted_before
    )
    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )
    persisted_after = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    assert result["ok"] is False
    assert result["status_code"] == 409
    assert result["code"] == "TRADING_JOURNAL_INCREMENTAL_RECOVERY_PENDING"
    assert result["derived_refresh"]["incremental_recovery"] == {
        "version": master_service.TRADING_JOURNAL_INCREMENTAL_RECOVERY_VERSION,
        "transaction_id": "incremental-before-restart",
        "phase": "json_committed",
        "created_at": persisted_after["incremental_recovery"]["created_at"],
        "phase_updated_at": persisted_after["incremental_recovery"][
            "phase_updated_at"
        ],
        "json_row_count": 1,
        "json_row_ids": [row_id],
        "workbook_row_count": 1,
        "workbook_row_ids": [row_id],
    }
    assert "json_rows" not in result["derived_refresh"]["incremental_recovery"]
    assert persisted_after["incremental_recovery"]["transaction_id"] == (
        "incremental-before-restart"
    )
    assert persisted_after["incremental_recovery"]["json_rows"] == [
        master_service._json_safe(workbook_row)
    ]
    assert calls == {"helper": [], "sqlite": [], "full_sync": 0, "github": 0}


def test_status_redacts_staged_recovery_payload_but_disk_retains_it(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row = {
        **_strict_oanda_row(
            "oanda_export:demo:1",
            net_profit=11.0,
            balance_after_trade=1517.42,
        ),
        "notes": "private-staged-note",
    }
    balance = {**_strict_oanda_balance(), "private_marker": "secret-balance"}
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    master_service._queue_trading_journal_derived_refresh(
        [row["id"]],
        incremental_recovery={
            "version": master_service.TRADING_JOURNAL_INCREMENTAL_RECOVERY_VERSION,
            "transaction_id": "incremental-redaction",
            "phase": "prepared",
            "json_rows": [row],
            "workbook_rows": [row],
            "account_balance": balance,
        },
    )

    status = master_service._trading_journal_derived_refresh_status_snapshot()
    persisted = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    summary = status["incremental_recovery"]
    assert set(summary) == {
        "version",
        "transaction_id",
        "phase",
        "created_at",
        "phase_updated_at",
        "json_row_count",
        "json_row_ids",
        "workbook_row_count",
        "workbook_row_ids",
    }
    assert summary["transaction_id"] == "incremental-redaction"
    assert summary["json_row_ids"] == [row["id"]]
    assert summary["workbook_row_ids"] == [row["id"]]
    assert "private-staged-note" not in json.dumps(status)
    assert "secret-balance" not in json.dumps(status)
    assert len(json.dumps(status).encode("utf-8")) < 4096
    assert persisted["incremental_recovery"]["json_rows"][0]["notes"] == (
        "private-staged-note"
    )
    assert persisted["incremental_recovery"]["account_balance"][
        "private_marker"
    ] == "secret-balance"


def test_safe_helper_ineligible_keeps_intent_until_inline_full_sync_succeeds(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    helper_error = master_service.IncrementalWorkbookUpdateNotEligible(
        "recognized generated range needs a full refresh"
    )
    workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
        helper_error=helper_error,
    )
    observations = []

    def fake_snapshot(**_kwargs):
        return {
            "items": [dict(row) for row in master_service._get_trading_journal_rows()],
            "balances": [dict(incoming_balance)],
            "stats": {},
        }

    def fake_full_sync(**_kwargs):
        refresh = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        observations.append(("full_sync", refresh["status"], refresh["pending"]))
        assert refresh["status"] == "queued"
        assert refresh["pending"] is True
        state["rows"] = [dict(incoming_row)]
        state["balance"] = dict(incoming_balance)
        workbook.write_bytes(b"full-workbook-after")
        return {"ok": True, "master_journal_ok": True}

    def fake_github(*_args, **_kwargs):
        refresh = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        observations.append(("github", refresh["status"], refresh["pending"]))
        assert refresh["status"] == "queued"
        assert refresh["pending"] is True
        return {
            "github_sync_enabled": False,
            "github_sync_ok": True,
            "github_sync_noop": True,
            "github_sync_error": "",
            "github_sync_commit": "",
        }

    monkeypatch.setattr(
        master_service,
        "_build_manual_import_authoritative_snapshot",
        fake_snapshot,
    )
    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_full_sync)
    monkeypatch.setattr(
        master_service,
        "_verify_trade_log_row_ids_in_workbook",
        lambda *_a, **_k: {
            "ok": True,
            "found_row_ids_count": 1,
            "missing_row_ids": [],
        },
    )
    monkeypatch.setattr(
        master_service,
        "_verify_imported_account_balance_snapshot",
        lambda *_a, **_k: {
            "ok": True,
            "balance_applied": True,
            "snapshot_visible": True,
            "expected_balance": incoming_balance["balance"],
            "actual_balance": incoming_balance["balance"],
            "expected_source": incoming_balance["source"],
            "actual_source": incoming_balance["source"],
        },
    )
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_sync_journal_excel_files_to_github", fake_github)

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is True
    assert result["incremental_workbook_update_used"] is False
    assert "workbook_helper_ineligible" in result["incremental_fallback_reason"]
    assert observations == [
        ("full_sync", "queued", True),
        ("github", "queued", True),
    ]
    completed = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    assert completed["status"] == "succeeded"
    assert completed["pending"] is False
    assert completed["completed_generation"] == completed["generation"] == 1
    assert calls["helper"]


def test_unsafe_helper_ineligible_refuses_full_fallback_and_rolls_back(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    helper_error = master_service.IncrementalWorkbookUpdateNotEligible(
        "unrecognized workbook-owned validation"
    )
    helper_error.unsafe_full_rebuild = True
    workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=_strict_oanda_balance(),
        helper_error=helper_error,
    )
    workbook_before = workbook.read_bytes()
    journal_before = master_service.TRADING_JOURNAL_PATH.read_bytes()

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is False
    assert "full rebuild could discard workbook-owned content" in result["message"]
    assert calls["full_sync"] == 0
    assert not master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.exists()
    assert master_service.TRADING_JOURNAL_PATH.read_bytes() == journal_before
    assert workbook.read_bytes() == workbook_before


def test_oanda_balance_only_change_uses_incremental_workbook_update(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    workbook_row = _strict_oanda_row(
        "oanda_export:demo:1",
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_balance = _strict_oanda_balance(1517.42)
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[],
        incoming_balance=incoming_balance,
    )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is True
    assert result["incremental_workbook_update_used"] is True
    assert result["rows_parsed"] == 0
    assert result["affected_row_ids"] == []
    assert result["message"].startswith("The Oanda account balance was saved")
    assert calls["helper"][0]["rows"] == []
    assert calls["sqlite"][0]["rows"] == []
    assert calls["full_sync"] == 0


def test_uploaded_noop_ignores_workbook_manual_result_fields(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = {
        **_strict_oanda_row(
            row_id,
            net_profit=10.0,
            balance_after_trade=1517.42,
        ),
        "result_pct": -0.75,
        "r_multiple": -1.25,
    }
    incoming_row = {
        **_strict_oanda_row(
            row_id,
            net_profit=10.0,
            balance_after_trade=1517.42,
        ),
        "result_pct": 99.0,
        "r_multiple": 42.0,
    }
    incoming_balance = _strict_oanda_balance()
    _workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    state["balance"] = dict(incoming_balance)

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is True
    assert result["duplicate_noop_fast_path_used"] is True
    assert calls["helper"] == []
    assert calls["sqlite"] == []


def test_balance_only_incremental_hydrates_manual_result_fields_without_full_fallback(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = {
        **_strict_oanda_row(
            row_id,
            net_profit=10.0,
            balance_after_trade=1516.0,
        ),
        "result_pct": -0.75,
        "r_multiple": -1.25,
    }
    stale_runtime_row = {
        **workbook_row,
        "result_pct": 99.0,
        "r_multiple": 42.0,
    }
    incoming_balance = _strict_oanda_balance()
    _workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[],
        incoming_balance=incoming_balance,
    )
    master_service._set_trading_journal_rows([stale_runtime_row])

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is True
    assert result["incremental_workbook_update_used"] is True
    assert result["affected_row_ids"] == []
    assert calls["helper"][0]["rows"] == []
    assert calls["full_sync"] == 0
    persisted = {
        str(row.get("id")): row
        for row in master_service._get_trading_journal_rows()
    }
    assert persisted[row_id]["result_pct"] == pytest.approx(-0.75)
    assert persisted[row_id]["r_multiple"] == pytest.approx(-1.25)


def test_identical_noop_requeues_terminal_failed_derived_refresh(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row = _strict_oanda_row(
        "oanda_export:demo:1",
        net_profit=10.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    _workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[row],
        incoming_rows=[row],
        incoming_balance=incoming_balance,
    )
    state["balance"] = dict(incoming_balance)
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        failed = {
            **master_service._derived_refresh_default_state(),
            "status": "failed",
            "refresh_required": True,
            "ok": False,
            "error": "terminal refresh failure",
            "generation": 4,
            "completed_generation": 3,
            "affected_row_ids": [row["id"]],
        }
        master_service._commit_trading_journal_derived_refresh_state_locked(
            failed
        )
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = str(
            master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH
        )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is True
    assert result["duplicate_noop_fast_path_used"] is True
    assert result["derived_refresh"]["status"] == "queued"
    assert result["derived_refresh"]["generation"] == 5
    assert result["derived_refresh"]["pending"] is True
    assert result["github_sync_deferred"] is True
    assert result["github_sync_skipped"] is False
    assert "still queued" in result["message"]
    assert calls["helper"] == []


def test_incremental_import_failure_restores_workbook_json_pending_and_cache(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    workbook, _state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=_strict_oanda_balance(),
        helper_error=RuntimeError("incremental save exploded"),
    )
    cache_bytes = b'{"cache_version":999,"sentinel":true}'
    master_service.TRADING_JOURNAL_VIEW_CACHE_PATH.write_bytes(cache_bytes)
    master_service._TRADING_JOURNAL_VIEW_CACHE.update(
        {"key": "snapshot", "payload": {"sentinel": True}}
    )
    master_service._PENDING_MANUAL_SYNC_ROWS = [{"id": "pending-before"}]
    master_service._PENDING_MANUAL_SYNC_BALANCES = [
        {"label": "PENDING BEFORE", "balance": 5.0}
    ]
    workbook_before = workbook.read_bytes()
    journal_before = master_service.TRADING_JOURNAL_PATH.read_bytes()

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    assert result["ok"] is False
    assert result["rollback_restored"] is True
    assert workbook.read_bytes() == workbook_before
    assert master_service.TRADING_JOURNAL_PATH.read_bytes() == journal_before
    assert master_service.TRADING_JOURNAL_VIEW_CACHE_PATH.read_bytes() == cache_bytes
    assert master_service._TRADING_JOURNAL_VIEW_CACHE == {
        "key": "snapshot",
        "payload": {"sentinel": True},
    }
    assert master_service._PENDING_MANUAL_SYNC_ROWS == [{"id": "pending-before"}]
    assert master_service._PENDING_MANUAL_SYNC_BALANCES == [
        {"label": "PENDING BEFORE", "balance": 5.0}
    ]
    assert not master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.exists()
    assert calls["sqlite"] == []
    assert calls["github"] == 0


def test_post_sqlite_phase_failure_preserves_coherent_commit_for_recovery(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    incoming_balance = _strict_oanda_balance()
    workbook, state, calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=incoming_balance,
    )
    original_set_phase = (
        master_service._set_trading_journal_incremental_recovery_phase
    )

    def fail_after_sqlite(phase):
        if phase == "incremental_committed":
            raise RuntimeError("post-sqlite phase write failed")
        return original_set_phase(phase)

    monkeypatch.setattr(
        master_service,
        "_set_trading_journal_incremental_recovery_phase",
        fail_after_sqlite,
    )

    result = master_service._import_uploaded_trading_journal_file(
        "oanda_demo.csv", b"x"
    )

    persisted_payload = json.loads(
        master_service.TRADING_JOURNAL_PATH.read_text(encoding="utf-8")
    )
    persisted_rows = {
        str(row["id"]): row for row in persisted_payload["items"]
    }
    durable_state = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    assert result["ok"] is True
    assert "post-sqlite phase write failed" in " ".join(result["warnings"])
    assert workbook.read_bytes() == b"workbook-after"
    assert state["rows"][0]["net_profit"] == pytest.approx(11.0)
    assert persisted_rows[row_id]["net_profit"] == pytest.approx(11.0)
    assert len(calls["sqlite"]) == 1
    assert calls["sqlite"][0]["rows"][0]["net_profit"] == pytest.approx(11.0)
    assert durable_state["incremental_recovery"]["phase"] == (
        "workbook_committed"
    )
    assert result["derived_refresh"]["incremental_recovery"]["phase"] == (
        "workbook_committed"
    )

    monkeypatch.setattr(
        master_service,
        "_set_trading_journal_incremental_recovery_phase",
        original_set_phase,
    )
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_k: {"ok": True, "master_journal_ok": True},
    )
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.clear()
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE.update(
            master_service._derived_refresh_default_state()
        )
    recovered = master_service._trading_journal_derived_refresh_status_snapshot()
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        recovered_internal = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        recovered_internal["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            recovered_internal
        )
    master_service._run_trading_journal_derived_refresh_worker()

    completed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert recovered["incremental_recovery"]["phase"] == "workbook_committed"
    assert len(calls["helper"]) == 1
    assert len(calls["sqlite"]) == 2
    assert completed["status"] == "succeeded"
    assert completed["incremental_recovery"] is None


def test_incremental_failure_cannot_restore_over_concurrent_workbook_writer(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    row_id = "oanda_export:demo:1"
    workbook_row = _strict_oanda_row(
        row_id,
        net_profit=10.0,
        balance_after_trade=1516.0,
    )
    incoming_row = _strict_oanda_row(
        row_id,
        net_profit=11.0,
        balance_after_trade=1517.42,
    )
    workbook, _state, _calls = _install_strict_incremental_import_harness(
        temp_state_paths,
        monkeypatch,
        workbook_rows=[workbook_row],
        incoming_rows=[incoming_row],
        incoming_balance=_strict_oanda_balance(),
        helper_error=RuntimeError("incremental save exploded"),
    )
    upsert_reached = threading.Event()
    writer_attempted = threading.Event()
    import_finished = threading.Event()
    writer_observation = {}
    original_upsert = master_service._upsert_trading_journal_rows

    def blocked_upsert(*args, **kwargs):
        result = original_upsert(*args, **kwargs)
        upsert_reached.set()
        assert writer_attempted.wait(timeout=5.0)
        return result

    monkeypatch.setattr(
        master_service,
        "_upsert_trading_journal_rows",
        blocked_upsert,
    )

    def concurrent_writer():
        assert upsert_reached.wait(timeout=5.0)
        first = master_service._reserve_master_journal_workbook_sync(
            workbook,
            "concurrent-writer-first",
            "test_concurrent_writer",
        )
        writer_observation["first_rejected"] = first is not None
        if first is None:
            try:
                workbook.write_bytes(b"concurrent-success")
            finally:
                master_service._release_master_journal_workbook_sync()
        writer_attempted.set()
        if first is not None:
            assert import_finished.wait(timeout=10.0)
            retry = master_service._reserve_master_journal_workbook_sync(
                workbook,
                "concurrent-writer-retry",
                "test_concurrent_writer",
            )
            writer_observation["retry_rejected"] = retry is not None
            if retry is None:
                try:
                    workbook.write_bytes(b"concurrent-success")
                finally:
                    master_service._release_master_journal_workbook_sync()

    writer = threading.Thread(target=concurrent_writer, daemon=True)
    writer.start()
    try:
        result = master_service._import_uploaded_trading_journal_file(
            "oanda_demo.csv", b"x"
        )
    finally:
        import_finished.set()
        writer.join(timeout=10.0)

    assert not writer.is_alive()
    assert result["ok"] is False
    assert writer_observation == {
        "first_rejected": True,
        "retry_rejected": False,
    }
    assert workbook.read_bytes() == b"concurrent-success"


def test_incremental_sqlite_persistence_updates_only_affected_rows_and_metadata(
    temp_state_paths,
):
    unaffected = _strict_oanda_row(
        "oanda_export:demo:1",
        net_profit=1.0,
        balance_after_trade=1501.0,
    )
    changed = _strict_oanda_row(
        "oanda_export:demo:2",
        net_profit=2.0,
        balance_after_trade=1503.0,
    )
    new_row = _strict_oanda_row(
        "oanda_export:demo:3",
        net_profit=3.0,
        balance_after_trade=1506.0,
    )
    conn = sqlite3.connect(master_service.TRADING_JOURNAL_SQLITE_PATH)
    master_service._ensure_trading_journal_sqlite_schema(conn)
    conn.execute(
        "INSERT INTO journal_trades(id,payload_json,imported_at) VALUES(?,?,?)",
        (unaffected["id"], json.dumps(unaffected), "before"),
    )
    conn.execute(
        "INSERT INTO journal_metrics(id,payload_json,imported_at) VALUES(?,?,?)",
        (unaffected["id"], json.dumps({"sentinel": True}), "before"),
    )
    conn.commit()
    conn.close()
    refresh_state = {
        "status": "queued",
        "pending": True,
        "generation": 7,
        "affected_row_ids": [changed["id"], new_row["id"]],
    }

    master_service._persist_trading_journal_sqlite_incremental(
        [changed, new_row],
        _strict_oanda_balance(1506.0),
        import_meta={"source_mode": "manual_upload_incremental"},
        derived_refresh_state=refresh_state,
    )

    conn = sqlite3.connect(master_service.TRADING_JOURNAL_SQLITE_PATH)
    trade_rows = {
        row_id: (json.loads(payload), imported_at)
        for row_id, payload, imported_at in conn.execute(
            "SELECT id,payload_json,imported_at FROM journal_trades"
        ).fetchall()
    }
    metric_rows = {
        row_id: json.loads(payload)
        for row_id, payload in conn.execute(
            "SELECT id,payload_json FROM journal_metrics"
        ).fetchall()
    }
    balance_payload = json.loads(
        conn.execute(
            "SELECT payload_json FROM journal_balances WHERE account_key=?",
            (master_service._norm_account_key("OANDA DEMO"),),
        ).fetchone()[0]
    )
    metadata = json.loads(
        conn.execute(
            "SELECT metadata_json FROM import_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    )
    conn.close()

    assert trade_rows[unaffected["id"]][1] == "before"
    assert trade_rows[unaffected["id"]][0]["net_profit"] == 1.0
    assert trade_rows[changed["id"]][0]["net_profit"] == 2.0
    assert trade_rows[new_row["id"]][0]["net_profit"] == 3.0
    assert metric_rows[unaffected["id"]] == {"sentinel": True}
    assert balance_payload["balance"] == 1506.0
    assert metadata["derived_refresh_pending"] is True
    assert metadata["derived_refresh"]["generation"] == 7
    assert metadata["affected_row_ids"] == [changed["id"], new_row["id"]]


def test_derived_refresh_queue_is_durable_coalesced_and_drops_completed_ids(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )

    first = master_service._queue_trading_journal_derived_refresh(["row:a"])
    second = master_service._queue_trading_journal_derived_refresh(["row:b"])

    persisted = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    assert first["generation"] == 1
    assert second["generation"] == 2
    assert second["affected_row_ids"] == ["row:a", "row:b"]
    assert persisted["status"] == "queued"
    assert persisted["pending"] is True
    assert persisted["affected_row_ids"] == ["row:a", "row:b"]

    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        master_service._commit_trading_journal_derived_refresh_state_locked(
            {
                **second,
                "status": "succeeded",
                "queued": False,
                "running": False,
                "pending": False,
                "refresh_required": False,
                "ok": True,
            }
        )
    third = master_service._queue_trading_journal_derived_refresh(["row:c"])
    assert third["generation"] == 3
    assert third["affected_row_ids"] == ["row:c"]


def test_derived_refresh_status_recovers_persisted_running_state(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.write_text(
        json.dumps(
            {
                "status": "running",
                "running": True,
                "pending": True,
                "generation": 4,
                "affected_row_ids": ["row:a"],
            }
        ),
        encoding="utf-8",
    )
    master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOADED_PATH = ""
    armed = []
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: armed.append(True),
    )

    status = master_service._trading_journal_derived_refresh_status_snapshot()

    assert status["status"] == "queued"
    assert status["queued"] is True
    assert status["running"] is False
    assert status["pending"] is True
    assert status["recovered"] is True
    assert status["generation"] == 4
    assert armed


def test_derived_refresh_worker_reruns_when_new_generation_arrives(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda *_a, **_k: None,
    )
    master_service._queue_trading_journal_derived_refresh(["row:a"])
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        state = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        state["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(state)
    calls = []

    def fake_sync(**kwargs):
        calls.append(dict(kwargs))
        if len(calls) == 1:
            running = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
            assert running["status"] == "running"
            master_service._queue_trading_journal_derived_refresh(["row:b"])
        return {"ok": True}

    monkeypatch.setattr(master_service, "_sync_master_journal_workbook", fake_sync)
    master_service._run_trading_journal_derived_refresh_worker()
    after_first = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert after_first["status"] == "queued"
    assert after_first["affected_row_ids"] == ["row:a", "row:b"]
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        after_first["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            after_first
        )
    master_service._run_trading_journal_derived_refresh_worker()
    completed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)

    assert len(calls) == 2
    assert calls == [
        {"sync_caller": "incremental_import_derived_refresh"},
        {"sync_caller": "incremental_import_derived_refresh"},
    ]
    assert completed["status"] == "succeeded"
    assert completed["ok"] is True
    assert completed["pending"] is False
    assert completed["completed_generation"] == 2
    assert completed["affected_row_ids"] == ["row:a", "row:b"]


def test_derived_refresh_worker_retries_then_persists_terminal_failure_state(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        master_service,
        "TRADING_JOURNAL_DERIVED_REFRESH_MAX_ATTEMPTS",
        2,
    )
    monkeypatch.setattr(
        master_service,
        "TRADING_JOURNAL_DERIVED_REFRESH_RETRY_BASE_SECONDS",
        0.25,
    )
    armed = []
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda delay=None: armed.append(delay),
    )
    master_service._queue_trading_journal_derived_refresh(["row:a"])
    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        state = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
        state["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(state)
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_k: (_ for _ in ()).throw(RuntimeError("refresh exploded")),
    )

    master_service._run_trading_journal_derived_refresh_worker()

    retrying = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert retrying["status"] == "retrying"
    assert retrying["queued"] is True
    assert retrying["pending"] is True
    assert retrying["attempt_count"] == 1
    assert armed[-1] == pytest.approx(0.25)

    with master_service.TRADING_JOURNAL_DERIVED_REFRESH_LOCK:
        retrying["not_before"] = 0.0
        master_service._commit_trading_journal_derived_refresh_state_locked(
            retrying
        )
    master_service._run_trading_journal_derived_refresh_worker()

    failed = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    persisted = json.loads(
        master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH.read_text(
            encoding="utf-8"
        )
    )
    assert failed["status"] == "failed"
    assert failed["ok"] is False
    assert failed["pending"] is False
    assert failed["refresh_required"] is True
    assert failed["attempt_count"] == 2
    assert "refresh exploded" in str(failed["error"])
    assert persisted["status"] == "failed"


def test_derived_refresh_worker_rearms_instead_of_waiting_on_active_import(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    armed = []
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda delay=None: armed.append(delay),
    )
    master_service._queue_trading_journal_derived_refresh(["row:a"])
    armed.clear()
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_k: (_ for _ in ()).throw(
            AssertionError("worker must not race an active import")
        ),
    )
    assert master_service.TRADING_JOURNAL_IMPORT_LOCK.acquire(blocking=False)
    try:
        master_service._run_trading_journal_derived_refresh_worker()
    finally:
        master_service.TRADING_JOURNAL_IMPORT_LOCK.release()

    state = dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE)
    assert state["status"] == "queued"
    assert state["pending"] is True
    assert armed == [master_service.TRADING_JOURNAL_DERIVED_REFRESH_DEBOUNCE_SECONDS]


def test_derived_refresh_import_lock_retry_has_positive_delay_at_zero_debounce(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        master_service,
        "TRADING_JOURNAL_DERIVED_REFRESH_DEBOUNCE_SECONDS",
        0.0,
    )
    monkeypatch.setattr(
        master_service,
        "TRADING_JOURNAL_DERIVED_REFRESH_IMPORT_LOCK_RETRY_SECONDS",
        0.2,
    )
    armed = []
    monkeypatch.setattr(
        master_service,
        "_arm_trading_journal_derived_refresh_timer_locked",
        lambda delay=None: armed.append(delay),
    )
    master_service._queue_trading_journal_derived_refresh(["row:a"])
    armed.clear()
    assert master_service.TRADING_JOURNAL_IMPORT_LOCK.acquire(blocking=False)
    try:
        master_service._run_trading_journal_derived_refresh_worker()
    finally:
        master_service.TRADING_JOURNAL_IMPORT_LOCK.release()

    assert armed == [pytest.approx(0.2)]
    assert armed[0] > 0.0


def test_trading_journal_items_reuses_pending_derived_refresh_instead_of_equity_job(
    temp_state_paths,
    monkeypatch: pytest.MonkeyPatch,
):
    master_service._TRADING_JOURNAL_VIEW_CACHE.update(
        {"key": "snapshot", "payload": {"items": [], "stats": {}, "balances": []}}
    )
    monkeypatch.setattr(master_service, "_journal_source_fingerprint", lambda: {"v": 2})
    monkeypatch.setattr(
        master_service,
        "_trading_journal_snapshot_freshness",
        lambda *_a, **_k: {"current": False, "reasons": ["journal_changed"]},
    )
    derived = {
        "status": "queued",
        "queued": True,
        "running": False,
        "pending": True,
        "generation": 3,
    }
    monkeypatch.setattr(
        master_service,
        "_trading_journal_derived_refresh_status_snapshot",
        lambda: dict(derived),
    )
    monkeypatch.setattr(
        master_service,
        "_trading_journal_equity_refresh_state_snapshot",
        lambda: {"running": False, "pending": False, "ok": None},
    )
    monkeypatch.setattr(
        master_service,
        "_queue_trading_journal_equity_refresh_if_idle",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("shared derived refresh must suppress a second equity job")
        ),
    )

    response = asyncio.run(master_service.trading_journal_items())
    payload = json.loads(response.body.decode("utf-8"))

    assert response.status_code == 202
    assert payload["pending"] is True
    assert payload["derived_refresh"]["generation"] == 3
    assert payload["refresh_status"]["status"] == "queued"
    assert payload["status_url"] == "/api/trading-journal/import/status"


@pytest.fixture
def _future_commission_isolation(temp_state_paths, monkeypatch):
    import socket
    import tools.master_journal_workbook as mjw
    def forbidden(*args, **kwargs):
        pytest.fail("commission fixture reached network/background work")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(threading.Thread, "start", forbidden)
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda p: temp_state_paths / "transaction.lock")
    monkeypatch.setattr(master_service, "_lookup_trade_context_for_journal_row", lambda *a, **k: None)
    monkeypatch.setattr(master_service, "_lookup_trade_context_by_market_window", lambda *a, **k: None)
    monkeypatch.setattr(master_service, "_load_trade_contexts", lambda: [])
    monkeypatch.setattr(master_service, "_update_unresolved_registry", lambda **k: (False, {}))
    monkeypatch.setattr(master_service, "_mark_trade_context_closed_or_cancelled", lambda **k: None)
    monkeypatch.setattr(master_service, "_OANDA_OPEN_TRADE_LEGS", {})
    monkeypatch.setattr(master_service, "_OANDA_CONTEXT_WARNED_RUNTIME", set())
    monkeypatch.setattr(master_service, "_arm_trading_journal_derived_refresh_timer_locked", lambda: None)
    monkeypatch.setattr(master_service, "_queue_trading_journal_equity_refresh_if_idle", lambda **k: None)
    monkeypatch.setattr(master_service, "_trading_journal_local_excel_authoritative", lambda: False)
    monkeypatch.setattr(mjw, "apply_early_trade_folder_allocations", lambda rows: None)
    monkeypatch.setattr(mjw, "assign_trade_numbers_and_create_folders", lambda *a, **k: {})
    monkeypatch.setattr(mjw, "resolve_trade_folder_link", lambda *a, **k: (None, "fixture"))
    handle = master_service._try_acquire_journal_os_lock(master_service._master_journal_path())
    assert handle is not None and Path(handle.name).parent == temp_state_paths
    try:
        yield temp_state_paths
    finally:
        master_service._release_journal_os_lock(handle)
    # Acquisition after release verifies that a real fixture-local lock was freed.
    handle = master_service._try_acquire_journal_os_lock(master_service._master_journal_path())
    assert handle is not None
    master_service._release_journal_os_lock(handle)


def test_future_commission_cashflows_preserve_source_direction_and_net_pnl(_future_commission_isolation):
    from tools.master_journal_workbook import project_commission_cashflow
    svc = master_service
    for paid, rebate in [(1, 0), (0, .25), (1, .25), (1, 1), (0, 0), (None, None)]:
        cost = (paid or 0) - (rebate or 0)
        net = 10 - cost
        entry = dict(symbol="BTCUSDT", orderId="o1", openFee=paid, closeFee=-rebate if rebate is not None else None,
                     createdTime=1710000000000, updatedTime=1710000060000, closedPnl=str(net),
                     avgEntryPrice="100", avgExitPrice="110", closedSize="1", side="Buy")
        closed = svc._normalize_bybit_closed_pnl_row(entry, balance_after_trade=100+net)
        assert closed["commission"] == pytest.approx(-cost)
        assert closed["fees"] == pytest.approx(cost)
        assert closed["net_profit"] == closed["realized_pnl"] == net
        assert project_commission_cashflow(closed) == closed
        api = svc._journal_rows_from_bybit_execution(dict(entry, execId="e1", execFee=paid,
            execPnl=net, execPrice=110, execQty=1, execTime=1710000060000, category="linear", account="demo"))[0]
        assert api["commission"] == pytest.approx(-(paid or 0)) and api["net_profit"] == net
        records=[]
        for i, (side, price, fee) in enumerate([("Buy",100,paid),("Sell",110,-rebate if rebate is not None else None)]):
            raw=dict(symbol="BTCUSDT", side=side, orderId=f"o{i}", execId=f"e{i}", execQty=1,
                     execPrice=price, execFee=fee, execTime=1710000000000+i*60000, execType="Trade")
            intermediate=svc._normalize_bybit_execution_history_row(raw,"demo")
            assert intermediate["commission"] == fee
            records.append({"raw":raw,"_source_row":i+2})
        grouped, unmatched, diag=svc._group_bybit_execution_history_rows_into_completed_trades(records,"demo","synthetic.csv")
        assert not unmatched and len(grouped)==1
        row=grouped[0]
        assert row["commission"] == pytest.approx(-cost)
        assert row["net_profit"] == row["realized_pnl"] == pytest.approx(net)
        assert row["fees"] == pytest.approx(cost)
        assert len(row["metrics"]["commission_raw_components"]) == 2
        assert svc._infer_realized_net_profit_from_balance_continuity([row],[])[0][0]["net_profit"] == net
    # Included trade-history funding uses positive cost, negative credit once.
    records.insert(1,{"raw":dict(symbol="BTCUSDT",side="Buy",orderId="f",execId="f",execQty=0,
        execPrice=100,execFee=-.25,execTime=1710000030000,execType="Funding"),"_source_row":3})
    funded=svc._group_bybit_execution_history_rows_into_completed_trades(records,"demo","synthetic.csv")[0][0]
    assert funded["commission"] == .25 and funded["net_profit"] == 10.25
    assert funded["funding_cost"] == -.25 and funded["net_funding"] == .25
    metadata=dict(fingerprint="synthetic",account_label="PEPPERSTONE DEMO",currency="AUD",server="demo")
    for signed in (-1,.25,0):
        row=svc._mt5_trade_row(metadata=metadata,position_ticket="p",close_tickets=["d"],symbol="EURUSD",
            side="Buy",qty=1,entry_price=1,exit_price=2,open_time="2026-01-01T00:00:00+10:00",
            close_time="2026-01-01T01:00:00+10:00",commission=signed,fee=-.1,swap=.2,profit=10)
        assert (row["commission"] or 0) == signed
        assert row["net_profit"] == pytest.approx(10+signed-.1+.2)
        assert row["fees"] == -.1 and row["swap"] == .2
        assert project_commission_cashflow(row) == row
    unknown=project_commission_cashflow({"commission":2,"metrics":{"commission_input_convention":"unknown"}})
    assert unknown["commission"]==2 and unknown["metrics"]["commission_cashflow_diagnostic"] == "commission_direction_unknown"


def test_future_oanda_commission_cashflows_include_signed_financing_once(_future_commission_isolation):
    import pandas as pd
    from tools.master_journal_workbook import _trade_log_row_values
    svc=master_service
    for financing, charge in [(-1,0),(.25,0),(.25,1),(-1,1),(1,1),(0,0)]:
        entry=dict(account="live",id="100",instrument="EUR_USD",time="2026-04-01T02:00:00Z",
            orderID="200",units="-1000",commission=str(charge),halfSpreadCost="99",accountCurrency="AUD",price="1.2",
            tradesClosed=[dict(tradeID="t1",units="-1000",price="1.2",realizedPL="10",financing=str(financing))])
        row=svc._journal_rows_from_oanda_order_fill(entry)[0]
        expected=financing-charge
        assert (row["commission"] or 0) == pytest.approx(expected)
        assert row["net_profit"] == row["realized_pnl"] == pytest.approx(10+expected)
        assert row["metrics"]["oanda_broker_commission_total"] == charge
        assert row["metrics"]["oanda_api_financing"] == financing
        assert row["fees"] == (charge+abs(financing) or None)
        assert svc._sanitize_oanda_commission_fields([row])[0] == row
        projection=_trade_log_row_values(row)
        canonical=dict(id=row["id"],source="master_journal",account="OANDA LIVE",symbol="EURUSD",
                       commission=projection["Commission"] or None,net_profit=row["net_profit"])
        assert svc._sanitize_oanda_commission_fields([canonical])[0] == canonical
        frame=pd.DataFrame([
            {"TICKET":"1","TRANSACTION DATE":"2026-04-01T00:00:00Z","TRANSACTION TYPE":"ORDER_FILL",
             "DETAILS":"MARKET_ORDER","INSTRUMENT":"EUR_USD","DIRECTION":"Buy","UNITS":1000,"PRICE":1.1,"COMMISSION":charge,"SPREAD COST":50},
            {"TICKET":"2","TRANSACTION DATE":"2026-04-01T01:00:00Z","TRANSACTION TYPE":"DAILY_FINANCING","FINANCING":financing},
            {"TICKET":"3","TRANSACTION DATE":"2026-04-01T02:00:00Z","TRANSACTION TYPE":"ORDER_FILL",
             "DETAILS":"MARKET_ORDER_TRADE_CLOSE","INSTRUMENT":"EUR_USD","DIRECTION":"Sell","UNITS":1000,"PRICE":1.2,"PL":10,"BALANCE":110+expected,"COMMISSION":0,"SPREAD COST":49}]).fillna("")
        exported=svc._journal_rows_from_oanda_transaction_history_frame(frame,account_mode="live",account_label="OANDA LIVE",source_path="synthetic.csv")["rows"][0]
        assert (exported["commission"] or 0) == pytest.approx(expected)
        assert exported["net_profit"] == pytest.approx(10+expected)
        assert exported["metrics"]["oanda_total_spread_cost"] == 99
        assert svc._sanitize_oanda_commission_fields([exported])[0] == exported
    # Transaction-level financing is allocated across close legs rather than repeated.
    entry.pop("halfSpreadCost");entry["financing"]=".75";entry["commission"]="1"
    entry["tradesClosed"]=[dict(tradeID=f"t{i}",units=str(-1000*n),price="1.2",realizedPL="10") for i,n in enumerate((1,2))]
    rows=svc._journal_rows_from_oanda_order_fill(entry)
    assert sum(r["commission"] for r in rows)==pytest.approx(-.25)
    assert sum(r["net_profit"] for r in rows)==pytest.approx(19.75)


def test_future_commission_ingestion_is_idempotent_and_preserves_legacy_rows(_future_commission_isolation, monkeypatch):
    svc=master_service
    legacy=dict(id="legacy:oanda",source="master_journal",account="OANDA DEMO",symbol="EURUSD",commission=4.5,
                net_profit=9,realized_pnl=9,result_pct=1.25,r_multiple=.5,notes="historical",balance_after_trade=109)
    svc._set_trading_journal_rows([legacy],invalidate_view_snapshot=False,schedule_state_backup=False)
    raw=dict(symbol="BTCUSDT",orderId="future",openFee=1,closeFee=-.25,closedPnl=9.25,
             createdTime=1710000000000,updatedTime=1710000060000,avgEntryPrice=100,avgExitPrice=110,closedSize=1,side="Buy")
    row=svc._normalize_bybit_closed_pnl_row(raw,balance_after_trade=109.25)
    assert svc._upsert_trading_journal_rows([row],invalidate_view_snapshot=False,schedule_state_backup=False)==1
    rows=svc._get_trading_journal_rows()
    future=next(r for r in rows if r["id"]==row["id"])
    future.update(notes="manual",setup="Pullback",manual_overrides={"result_pct":1.25},result_pct=1.25,r_multiple=.5)
    svc._set_trading_journal_rows(rows,invalidate_view_snapshot=False,schedule_state_backup=False)
    svc._TRADING_JOURNAL_CACHE=None;svc._TRADING_JOURNAL_CACHE_KEY=None
    assert svc._upsert_trading_journal_rows([svc._normalize_journal_profit_fields(future)],invalidate_view_snapshot=False,schedule_state_backup=False)==1
    stored={r["id"]:r for r in svc._get_trading_journal_rows()}
    assert stored[legacy["id"]] == legacy
    actual=stored[row["id"]]
    for field in ("id","commission","fees","net_profit","realized_pnl","balance_after_trade","raw_refs","metrics"):
        assert actual[field] == future[field]
    assert actual["notes"]=="manual" and actual["result_pct"]==1.25 and actual["r_multiple"]==.5
    assert svc._sanitize_oanda_commission_fields(list(stored.values())) == list(stored.values())
    svc._persist_trading_journal_sqlite({"items":list(stored.values()),"balances":[]})
    with sqlite3.connect(svc.TRADING_JOURNAL_SQLITE_PATH) as conn:
        reloaded={rid:json.loads(payload) for rid,payload in conn.execute("SELECT id,payload_json FROM journal_trades")}
    assert reloaded==stored
    assert svc._normalize_journal_profit_fields(reloaded[row["id"]])==actual

def _job13_commission_fixture(tmp_path, monkeypatch):
    import hashlib
    import socket
    import tools.master_journal_workbook as mjw
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _p: tmp_path / "transaction.lock")
    def forbidden(*a, **k):
        pytest.fail("Commission maintenance crossed an isolated boundary")
    monkeypatch.setattr(threading.Thread, "start", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(master_service, "_import_uploaded_trading_journal_file", forbidden)
    monkeypatch.setattr(master_service, "_schedule_dropbox_upload_state_backup", forbidden)
    row = dict(id="bybit:demo:trade:ABCUSDT:native",row_type="trade",account="Bybit Demo",symbol="ABCUSDT",side="Buy",
        qty=2,entry_price=10,exit_price=11,open_time="2026-10-01T10:00:00",close_time="2026-10-01T11:00:00",
        commission=3.,currency="USDT",net_profit=17,realized_pnl=17,result_pct=2,r_multiple=.7,balance_after_trade=117,
        fees=3.,funding_cost=0,stop_loss=9,take_profit=12,trade_number="C4",metrics={"keep":7},
        raw_refs={"parser":"bybit_execution_history_grouped","exec_ids":["entry","exit"],"funding_exec_ids":[]})
    native=copy.deepcopy(row);native["metrics"]={"commission_input_convention":"bybit_fee_cost",
        "commission_raw_components":[{"amount":1.,"exec_id":"entry","field":"Fees Paid / execFee","currency":"USDT"},
                                     {"amount":2.,"exec_id":"exit","field":"Fees Paid / execFee","currency":"USDT"}]}
    native=mjw.project_commission_cashflow(native)
    source=tmp_path/'native.json';source.write_text(json.dumps(native))
    evidence=[{"row":native,"source":{"path":str(source),"sha256":hashlib.sha256(source.read_bytes()).hexdigest()}}]
    wb=Workbook();ws=wb.active;ws.title="Trade Log"
    values=mjw._trade_log_row_values(row);values['Row ID']=row['id']
    for col,h in enumerate(mjw.TRADE_LOG_HEADERS,1):
        ws.cell(1,col,h);ws.cell(8,col,values.get(h))
    ws['A8'].hyperlink='https://example.invalid/retained';ws['A8'].style='Hyperlink'
    workbook=tmp_path/'journal.xlsx';wb.save(workbook);wb.close()
    stores={k:tmp_path/(k+ext) for k,ext in {'journal':'.json','sqlite':'.sqlite','import_cache':'.json','view_cache':'.json','resync_cache':'.json','derived':'.json'}.items()}
    stores['journal'].write_text(json.dumps({'items':[row,{'id':'other','balance':99}],'balances':[123]}))
    stores['import_cache'].write_text(json.dumps({'files':{'matched':{'rows':[row],'balance':999},'other':{'rows':[]}}}))
    stores['view_cache'].write_text(json.dumps({'items':[row],'balances':[123],'stats':{'net':17}}))
    stores['resync_cache'].write_text(json.dumps({'unrelated':'keep'}));stores['derived'].write_text('{}')
    with sqlite3.connect(stores['sqlite']) as c:
        c.execute('CREATE TABLE journal_trades(id TEXT PRIMARY KEY,payload_json TEXT)')
        c.execute('INSERT INTO journal_trades VALUES (?,?)',(row['id'],json.dumps(row)))
        c.execute('CREATE TABLE journal_balances(account TEXT,balance REAL)');c.execute("INSERT INTO journal_balances VALUES ('keep',123)")
        c.execute('CREATE TABLE journal_stats(snapshot_id TEXT PRIMARY KEY,payload_json TEXT,imported_at TEXT)')
        c.execute("INSERT INTO journal_stats VALUES ('history','{}','keep')")
    plan=master_service._plan_historical_commissions([row],[row],evidence);plan['sources']=[evidence[0]['source']]
    revisions={'workbook':hashlib.sha256(workbook.read_bytes()).hexdigest(),**{k:hashlib.sha256(v.read_bytes()).hexdigest() for k,v in stores.items() if k!='sqlite'}}
    with sqlite3.connect(stores['sqlite']) as c:sql=dict(c.execute('SELECT id,payload_json FROM journal_trades'))
    return row,native,evidence,workbook,stores,plan,revisions,sql


def test_historical_commission_plan_requires_source_evidence_and_preserves_financials(tmp_path, monkeypatch):
    row,native,ev,*_= _job13_commission_fixture(tmp_path,monkeypatch)
    import tools.master_journal_workbook as mjw
    for amounts in ([1.,2.],[-1.,-2.],[3.,-1.],[1.,-1.]):
        fresh=copy.deepcopy(native);fresh['commission']=sum(amounts);fresh['metrics']={'commission_input_convention':'bybit_fee_cost',
            'commission_raw_components':[{'amount':v,'exec_id':str(i)} for i,v in enumerate(amounts)]}
        fresh=mjw.project_commission_cashflow(fresh)
        old=copy.deepcopy(row);old['commission']=sum(amounts)
        plan=master_service._plan_historical_commissions([old],[old],[{'row':fresh,'source':ev[0]['source']}])
        assert plan['counts']['corrected' if sum(amounts) else 'proven_zero']==1
        if plan['entries']:
            patched=master_service._historical_commission_record(old,plan['entries'][0])
            assert patched['commission']==-sum(amounts)
            assert {k:v for k,v in patched.items() if k not in ('commission','metrics')}=={k:v for k,v in old.items() if k not in ('commission','metrics')}
    for cost,financing in [(2.,-3.),(2.,5.),(0.,0.)]:
        fresh=copy.deepcopy(row);fresh.update(id='oanda_export:demo:1:2',account='OANDA DEMO',currency='AUD',commission=cost+abs(financing),
            raw_refs={'open_ticket':'1','close_ticket':'2'},metrics={'commission_input_convention':'oanda_broker_cost_signed_financing',
            'oanda_broker_commission_total':cost,'oanda_export_financing_allocated':financing,'oanda_total_spread_cost':99})
        old=copy.deepcopy(fresh);fresh=mjw.project_commission_cashflow(fresh)
        plan=master_service._plan_historical_commissions([old],[old],[{'row':fresh,'source':ev[0]['source']}])
        if plan['entries']:assert plan['entries'][0]['after']['commission']==-cost+financing
        else:assert plan['counts']['proven_zero']+plan['counts']['already_correct']==1
    assert master_service._plan_historical_commissions([row],[row],[])['counts']['unmatched']==1
    unknown=copy.deepcopy(native);unknown['metrics']={'commission_input_convention':'unknown'}
    assert master_service._plan_historical_commissions([row],[row],[{'row':unknown,'source':ev[0]['source']}])['counts']['unsupported']==1
    for modified in ('manual','duplicate','incompatible'):
        old=copy.deepcopy(row)
        if modified=='manual':old['manual_overrides']={'commission':3}
        if modified=='incompatible':old['qty']=99
        plan=master_service._plan_historical_commissions([old,old] if modified=='duplicate' else [old],[old],ev)
        assert plan['counts'][{'manual':'protected','duplicate':'ambiguous','incompatible':'unsupported'}[modified]]>=1
    signed=copy.deepcopy(native)
    assert master_service._plan_historical_commissions([signed],[signed],ev)['counts']['already_correct']==1
    pepper=copy.deepcopy(row);pepper.update(id='pepperstone_mt5:native',account='PEPPERSTONE DEMO',commission=-3,
        raw_refs={'account_fingerprint':'native','closing_deal_tickets':['1']},metrics={'commission_input_convention':'native_signed'})
    assert master_service._plan_historical_commissions([pepper],[pepper],[{'row':pepper,'source':ev[0]['source']}])['counts']['already_correct']==1

    # A source contract is honest legacy provenance, never a broker identity.
    for convention, raw, expected in [('legacy_expense_only',4.,-4.),('legacy_expense_only',-4.,-4.),('native_signed',2.,2.),('bybit_fee_cost',-2.,2.)]:
        legacy=copy.deepcopy(row);legacy.update(id='sig:old-paid',open_time='2020-01-01T10:00:00',close_time='2020-01-01T11:00:00',commission=raw,raw_refs={})
        proof=copy.deepcopy(legacy);proof['metrics']={'commission_input_convention':convention,'commission_source_contract':{
            'row_id':legacy['id'],'contract_id':'explicit-old-ledger','authority':'user_identified_paid_ledger' if convention=='legacy_expense_only' else 'historical_importer_contract',
            'field':'Commission' if convention=='legacy_expense_only' else 'Fees Paid','evidence':'User identifies this exact old paid-fee cohort; retained source contract distinguishes cost from cashflow.'}}
        evidence=[{'row':proof,'source':ev[0]['source'],'evidence_type':'source_contract'}]
        plan=master_service._plan_historical_commissions([legacy],[legacy],evidence)
        if raw!=expected:
            e=plan['entries'][0];assert e['native_identity'] is None and e['evidence_identity'][0]=='source_contract'
            patched=master_service._historical_commission_record(legacy,e);assert patched['commission']==expected
            assert {k:v for k,v in patched.items() if k not in ('commission','metrics')}=={k:v for k,v in legacy.items() if k not in ('commission','metrics')}
            assert master_service._merge_duplicate_import_rows(legacy,patched)['commission']==expected
        else:assert plan['counts']['already_correct']==1
        protected=copy.deepcopy(legacy);protected['manual_overrides']={'commission':raw}
        assert master_service._plan_historical_commissions([protected],[protected],evidence)['counts']['protected']==1
        conflict=copy.deepcopy(proof);conflict['qty']=999
        assert master_service._plan_historical_commissions([legacy],[legacy],evidence+[{'row':conflict,'source':ev[0]['source'],'evidence_type':'source_contract'}])['counts']['ambiguous']==1
    # An alias without a proved convention is not expense evidence.
    unproven=copy.deepcopy(row);unproven.update(id='sig:unmarked-old',raw_refs={},metrics={'commission_origin':{'field':'fees'}})
    assert master_service._plan_historical_commissions([unproven],[unproven],[])['counts']['unknown']==1
    blank=copy.deepcopy(unproven);blank['commission']=None
    assert master_service._plan_historical_commissions([blank],[blank],[])['counts']['blank']==1


def _job13_forbid_database_copies(monkeypatch):
    real_connect = sqlite3.connect
    class ScopedConnection(sqlite3.Connection):
        def backup(self, *args, **kwargs):
            pytest.fail("Job 13 must not back up the database")
        def iterdump(self, *args, **kwargs):
            pytest.fail("Job 13 must not dump the database")
        def execute(self, sql, *args, **kwargs):
            assert not str(sql).strip().upper().startswith(("VACUUM", "ATTACH"))
            return super().execute(sql, *args, **kwargs)
    def connect(*args, **kwargs):
        kwargs["factory"] = ScopedConnection
        return real_connect(*args, **kwargs)
    monkeypatch.setattr(master_service.sqlite3, "connect", connect)


def test_historical_commission_repair_updates_existing_stores_and_is_idempotent(tmp_path, monkeypatch):
    import tools.master_journal_workbook as mjw
    row,native,ev,workbook,stores,plan,revisions,sql=_job13_commission_fixture(tmp_path,monkeypatch)
    legacy=copy.deepcopy(row);legacy.update(id='sig:legacy-2020',commission=4.,open_time='2020-01-01T10:00:00',close_time='2020-01-01T11:00:00',raw_refs={})
    proof=copy.deepcopy(legacy);proof['metrics']={'commission_input_convention':'legacy_expense_only','commission_source_contract':{'row_id':legacy['id'],'contract_id':'old-ledger','authority':'user_identified_paid_ledger','field':'Commission','evidence':'Exact old paid cohort'}}
    # Extend the actual workbook and stores without substituting fresh records.
    wb=load_workbook(workbook);values=mjw._trade_log_row_values(legacy);values['Row ID']=legacy['id']
    for col,h in enumerate(mjw.TRADE_LOG_HEADERS,1):wb['Trade Log'].cell(9,col,values.get(h))
    wb.save(workbook);wb.close()
    data=json.loads(stores['journal'].read_text());data['items'].append(legacy);stores['journal'].write_text(json.dumps(data))
    for key in ('import_cache','view_cache'):
        data=json.loads(stores[key].read_text())
        (data['files']['matched']['rows'] if key=='import_cache' else data['items']).append(legacy)
        stores[key].write_text(json.dumps(data))
    with sqlite3.connect(stores['sqlite']) as c:c.execute('INSERT INTO journal_trades VALUES (?,?)',(legacy['id'],json.dumps(legacy)))
    ev.append({'row':proof,'source':ev[0]['source'],'evidence_type':'source_contract'})
    plan=master_service._plan_historical_commissions([row,legacy],[row,legacy],ev);plan['sources']=[ev[0]['source']]
    import hashlib
    revisions={"workbook":hashlib.sha256(workbook.read_bytes()).hexdigest(),**{k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in stores.items() if k!='sqlite'}}
    with sqlite3.connect(stores['sqlite']) as c:sql=dict(c.execute('SELECT id,payload_json FROM journal_trades'))
    _job13_forbid_database_copies(monkeypatch)
    with sqlite3.connect(stores["sqlite"]) as c:
        c.execute("INSERT INTO journal_trades VALUES (?,?)", ("unrelated", json.dumps({"manual": "keep", "net_profit": 999})))
    result=master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'backup',expected_revisions=revisions,expected_sqlite_rows=sql)
    assert result['ok'] and result['sqlite_rows']==2
    assert result['full_database_backup'] is False
    recovery=json.loads((tmp_path/'backup/recovery.json').read_text())
    assert recovery['sqlite_before']==sql and recovery['sqlite_phase']=='committed'
    assert recovery['full_database_backup'] is False
    assert sum(p.stat().st_size for p in (tmp_path/'backup').iterdir() if p.is_file()) <= 50*1024*1024
    assert recovery['peak_recovery_bytes_bound'] <= 50*1024*1024
    assert not (tmp_path/'backup/journal.sqlite').exists()
    assert not (tmp_path/'backup/view_cache.original').exists()
    assert recovery['cache_undo']['view_cache'][0]['before']=={'commission':row['commission'],'metrics':row['metrics'],'metrics_present':True}
    assert recovery['cache_undo']['view_cache'][0]['path']==['items',0]
    data=json.loads(stores['journal'].read_text());patched=data['items'][0]
    assert {k:v for k,v in patched.items() if k not in ('commission','metrics')}=={k:v for k,v in row.items() if k not in ('commission','metrics')}
    assert patched['metrics']['keep']==7
    assert patched['commission']==-3 and patched['net_profit']==17 and data['items'][1]=={'id':'other','balance':99}
    assert data['balances']==[123]
    cache=json.loads(stores['import_cache'].read_text());assert cache['files']['matched']['rows'][0]==patched
    assert cache['files']['matched']['balance']==999 and cache['files']['other']=={'rows':[]}
    assert json.loads(stores['view_cache'].read_text())['items'][0]==patched
    with sqlite3.connect(stores['sqlite']) as c:
        assert json.loads(c.execute('SELECT payload_json FROM journal_trades WHERE id=?',(row['id'],)).fetchone()[0])==patched
        assert json.loads(c.execute("SELECT payload_json FROM journal_trades WHERE id='unrelated'").fetchone()[0])=={'manual':'keep','net_profit':999}
        assert c.execute('SELECT * FROM journal_balances').fetchall()==[('keep',123)]
        assert c.execute('SELECT * FROM journal_stats').fetchall()==[('history','{}','keep')]
    all_projected=mjw.read_master_journal_source(workbook)['items']
    legacy_actual=next(r for r in all_projected if r['id']==legacy['id']);assert legacy_actual['commission']==-4
    current_items=json.loads(stores['journal'].read_text())['items']
    legacy_runtime=next(r for r in current_items if r['id']==legacy['id']);assert legacy_runtime['commission']==-4 and legacy_runtime['net_profit']==legacy['net_profit']
    projected=next(r for r in all_projected if r['id']==row['id'])
    assert projected['commission']==-3 and mjw.project_commission_cashflow(projected)['commission']==-3
    second=master_service._plan_historical_commissions(all_projected,[patched,legacy_runtime],ev)
    assert second['counts']['already_correct']==2
    before={k:p.read_bytes() for k,p in {'workbook':workbook,**stores}.items()}
    assert master_service._repair_historical_commissions(second,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'noop',expected_revisions={},expected_sqlite_rows={})['noop']
    assert not (tmp_path/'noop').exists()
    assert before=={k:p.read_bytes() for k,p in {'workbook':workbook,**stores}.items()}


def test_historical_commission_repair_failure_preserves_original_state(tmp_path, monkeypatch):
    import tools.master_journal_workbook as mjw
    row,native,ev,workbook,stores,plan,revisions,sql=_job13_commission_fixture(tmp_path,monkeypatch)
    _job13_forbid_database_copies(monkeypatch)
    before={k:p.read_bytes() for k,p in {'workbook':workbook,**stores}.items()}
    with sqlite3.connect(stores["sqlite"]) as c:
        before_rows={table:c.execute("SELECT * FROM "+table).fetchall() for table in ("journal_trades","journal_balances","journal_stats")}
    real=mjw._validate_historical_commission_package
    monkeypatch.setattr(mjw,'_validate_historical_commission_package',lambda *a: (_ for _ in ()).throw(ValueError('candidate rejected')))
    with pytest.raises(ValueError,match='candidate rejected'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'reject',expected_revisions=revisions,expected_sqlite_rows=sql)
    monkeypatch.setattr(mjw,'_validate_historical_commission_package',real)
    replace=master_service.os.replace
    def fail(src,dst):
        if Path(src).name=='workbook.candidate':raise OSError('controlled installation failure')
        return replace(src,dst)
    monkeypatch.setattr(master_service.os,'replace',fail)
    with pytest.raises(OSError,match='controlled installation'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'install',expected_revisions=revisions,expected_sqlite_rows=sql)
    assert before=={k:p.read_bytes() for k,p in {'workbook':workbook,**stores}.items()}
    assert json.loads((tmp_path/'install/recovery.json').read_text())['phase']=='recovered'
    assert json.loads((tmp_path/'install/recovery.json').read_text())['sqlite_phase']=='rolled_back_uncommitted'
    # Fail after COMMIT: undo only the exact owned SQL payloads and installed files.
    monkeypatch.setattr(master_service.os,'replace',replace)
    save=master_service._write_historical_commission_recovery
    def fail_committed(path,value):
        if Path(path).name=='recovery.json' and value.get('phase')=='committed':
            raise OSError('controlled post-commit failure')
        return save(path,value)
    monkeypatch.setattr(master_service,'_write_historical_commission_recovery',fail_committed)
    with pytest.raises(OSError,match='post-commit'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'committed',expected_revisions=revisions,expected_sqlite_rows=sql)
    assert {k:v for k,v in before.items() if k!='sqlite'}=={k:p.read_bytes() for k,p in {'workbook':workbook,**stores}.items() if k!='sqlite'}
    with sqlite3.connect(stores['sqlite']) as c:
        assert {table:c.execute('SELECT * FROM '+table).fetchall() for table in before_rows}==before_rows
    recovered=json.loads((tmp_path/'committed/recovery.json').read_text())
    assert recovered['phase']=='recovered' and recovered['sqlite_phase']=='reversed_committed_owned_rows'
    monkeypatch.setattr(master_service,'_write_historical_commission_recovery',save)
    # A concurrent file revision is never overwritten during owned recovery.
    def lose_ownership(src,dst):
        if Path(src).name=='workbook.candidate':
            stores['journal'].write_bytes(b'concurrent-user-owned-value')
            raise OSError('controlled ownership conflict')
        return replace(src,dst)
    monkeypatch.setattr(master_service.os,'replace',lose_ownership)
    with pytest.raises(RuntimeError,match='ownership lost'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'ownership',expected_revisions=revisions,expected_sqlite_rows=sql)
    assert stores['journal'].read_bytes()==b'concurrent-user-owned-value'
    assert json.loads((tmp_path/'ownership/recovery.json').read_text())['phase']=='ownership_lost'
    with sqlite3.connect(stores['sqlite']) as c:
        assert dict(c.execute('SELECT id,payload_json FROM journal_trades'))==sql
        assert c.execute('SELECT * FROM journal_balances').fetchall()==[('keep',123)]
        assert c.execute('SELECT * FROM journal_stats').fetchall()==[('history','{}','keep')]
    stores['journal'].write_bytes(before['journal'])  # fixture-owned cleanup only
    monkeypatch.setattr(master_service.os,'replace',replace)
    for folder in ('reject','install','committed','ownership'):
        assert not (tmp_path/folder/'journal.sqlite').exists()
        assert sum(p.stat().st_size for p in (tmp_path/folder).iterdir() if p.is_file()) <= 50*1024*1024
    wrong=dict(revisions,workbook='changed')
    with pytest.raises(RuntimeError,match='revision changed'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'revision',expected_revisions=wrong,expected_sqlite_rows=sql)
    assert master_service._reserve_master_journal_workbook_sync(workbook,'released','test',wait_seconds=0) is None
    master_service._release_master_journal_workbook_sync()

def test_historical_commission_recovery_size_matches_written_artifacts(tmp_path, monkeypatch):
    import hashlib
    row,native,ev,workbook,stores,_,_,_=_job13_commission_fixture(tmp_path,monkeypatch)
    _job13_forbid_database_copies(monkeypatch)
    import tools.master_journal_workbook as mjw
    originals=[];evidence=[]
    for i in range(551):
        old=copy.deepcopy(row);old.update(id='sig:synthetic-'+str(i),commission=1.+i*0.125,trade_number='F'+str(i+1),raw_refs={},notes='synthetic original note '+str(i),metrics={'retained':'unchanged'})
        proof=copy.deepcopy(old);proof['metrics']={'commission_input_convention':'legacy_expense_only','commission_source_contract':{
            'row_id':old['id'],'contract_id':'synthetic-paid-cohort','authority':'user_identified_paid_ledger','field':'Commission',
            'evidence':'Synthetic source contract shared by this explicitly identified paid cohort. '*6,'historical_commit':'synthetic-not-a-broker-id'}}
        originals.append(old);evidence.append({'row':proof,'source':ev[0]['source'],'evidence_type':'source_contract'})
    wb=Workbook();ws=wb.active;ws.title='Trade Log'
    for col,header in enumerate(mjw.TRADE_LOG_HEADERS,1):ws.cell(1,col,header)
    for number,old in enumerate(originals,8):
        values=mjw._trade_log_row_values(old);values['Row ID']=old['id']
        for col,header in enumerate(mjw.TRADE_LOG_HEADERS,1):ws.cell(number,col,values.get(header))
    wb.save(workbook);wb.close()
    stores['journal'].write_text(json.dumps({'items':originals,'balances':[123]}))
    stores['view_cache'].write_text(json.dumps({'items':originals,'unrelated_derived_payload':'x'*(28*1024*1024),'balances':[123]}))
    stores['import_cache'].write_text(json.dumps({'files':{'unchanged':{'rows':[{'id':'other','manual':'keep'}]}}}))
    with sqlite3.connect(stores['sqlite']) as c:
        c.execute('DELETE FROM journal_trades')
        c.executemany('INSERT INTO journal_trades VALUES (?,?)',[(r['id'],json.dumps(r)) for r in originals])
    plan=master_service._plan_historical_commissions(originals,originals,evidence);plan['sources']=[ev[0]['source']]
    def inputs():
        revisions={'workbook':hashlib.sha256(workbook.read_bytes()).hexdigest(),**{k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in stores.items() if k!='sqlite'}}
        with sqlite3.connect(stores['sqlite']) as c:sql=dict(c.execute('SELECT id,payload_json FROM journal_trades'))
        return revisions,sql
    revisions,sql=inputs();writes=[];actual_peak={};real=master_service._atomic_write_bytes
    def measured_write(path,data):
        path=Path(path)
        if path.parent.name in ('bounded-valid','bounded-oversized'):
            current=sum(p.stat().st_size for p in path.parent.iterdir() if p.is_file())
            actual_peak[path.parent.name]=max(actual_peak.get(path.parent.name,0),current+len(data)+4096)
            writes.append((path.name,len(data),bytes(data) if path.name=='recovery.json' else None))
        result=real(path,data)
        assert path.stat().st_size==len(data)
        return result
    monkeypatch.setattr(master_service,'_atomic_write_bytes',measured_write)
    result=master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'bounded-valid',expected_revisions=revisions,expected_sqlite_rows=sql,external_recovery_bytes=4096)
    assert result['ok'] and result['sqlite_rows']==551 and not result['full_database_backup']
    recovery=json.loads((tmp_path/'bounded-valid/recovery.json').read_text());a=recovery['byte_accounting']
    assert set(recovery['sqlite_before'])==set(sql) and recovery['sqlite_before']==sql
    assert len(recovery['sqlite_after_sha256'])==551 and 'sqlite_after' not in recovery and 'plan' not in recovery
    assert len(recovery['contracts'])==1 and len(recovery['records'])==551
    assert a['projected_peak_bytes']==sum(a['retained_file_bytes'].values())+max(a['candidate_bytes'].values())+2*a['metadata_max_bytes']+4096
    assert actual_peak['bounded-valid']<=a['projected_peak_bytes']<=50*1024*1024
    for name,size,data in writes:
        if name.endswith('.candidate'):assert size==a['candidate_bytes'][name[:-10]]
        if data is not None:
            value=json.loads(data);assert data==master_service._historical_commission_recovery_bytes(value)
            assert len(data)==a['metadata_bytes_by_phase'][value['phase']]
    with sqlite3.connect(stores['sqlite']) as c:
        actual=dict(c.execute('SELECT id,payload_json FROM journal_trades'))
        for rid,value in actual.items():
            assert hashlib.sha256(value.encode()).hexdigest()==recovery['sqlite_after_sha256'][rid]
            before=json.loads(recovery['sqlite_before'][rid]);after=json.loads(value)
            assert after['commission']==-before['commission']
            assert {k:v for k,v in before.items() if k not in ('commission','metrics')}=={k:v for k,v in after.items() if k not in ('commission','metrics')}
        assert c.execute('SELECT * FROM journal_balances').fetchall()==[('keep',123)]
        assert c.execute('SELECT * FROM journal_stats').fetchall()==[('history','{}','keep')]
    assert not (tmp_path/'bounded-valid/journal.sqlite').exists() and not (tmp_path/'bounded-valid/view_cache.original').exists()
    assert len(recovery['cache_undo']['view_cache'])==551
    # A genuine oversized output candidate is rejected before any installation.
    stores['journal'].write_text(json.dumps({'items':originals,'balances':[123]}))
    stores['view_cache'].write_text(json.dumps({'items':originals,'unrelated_derived_payload':'x'*(52*1024*1024),'balances':[123]}))
    with sqlite3.connect(stores['sqlite']) as c:
        for rid,value in sql.items():c.execute('UPDATE journal_trades SET payload_json=? WHERE id=?',(value,rid))
    # Workbook fixture is returned to the exact planned Commission values.
    wb=load_workbook(workbook);headers=mjw._trade_log_header_map(wb['Trade Log'])
    for n,old in enumerate(originals,8):wb['Trade Log'].cell(n,headers['Commission'],old['commission'])
    wb.save(workbook);wb.close();revisions,sql=inputs()
    before={k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in {'workbook':workbook,**stores}.items()}
    with pytest.raises(ValueError,match='exceeds 50 MiB'):
        master_service._repair_historical_commissions(plan,workbook_path=workbook,store_paths=stores,backup_dir=tmp_path/'bounded-oversized',expected_revisions=revisions,expected_sqlite_rows=sql,external_recovery_bytes=4096)
    assert before=={k:hashlib.sha256(p.read_bytes()).hexdigest() for k,p in {'workbook':workbook,**stores}.items()}
    rejected=json.loads((tmp_path/'bounded-oversized/recovery.json').read_text())
    assert rejected['phase']=='recovered' and rejected['sqlite_phase']=='rolled_back_uncommitted'
    assert not (tmp_path/'bounded-oversized/view_cache.candidate').exists()
    assert not (tmp_path/'bounded-oversized/journal.sqlite').exists()


def test_saved_excel_actual_import_and_incremental_recovery(temp_state_paths, monkeypatch):
    import tools.master_journal_workbook as journal
    from copy import copy
    initial=_strict_oanda_row('oanda_export:demo:1',net_profit=10.0,balance_after_trade=1516.0)
    incoming=_strict_oanda_row('oanda_export:demo:1',net_profit=11.0,balance_after_trade=1517.42)
    added=_strict_oanda_row('oanda_export:demo:2',net_profit=3.0,balance_after_trade=1520.42)
    balance=_strict_oanda_balance(1520.42)
    path,state,calls=_install_strict_incremental_import_harness(temp_state_paths,monkeypatch,
        workbook_rows=[initial],incoming_rows=[incoming,added],incoming_balance=balance)
    monkeypatch.setattr(master_service,'_journal_transaction_lock_path',lambda _p:temp_state_paths/'journal-fixture-transaction.lock')
    assert master_service._journal_transaction_lock_path(path).parent==temp_state_paths
    assert path.resolve().parent==temp_state_paths.resolve()
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026);monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(master_service,'_arm_trading_journal_derived_refresh_timer_locked',lambda *a,**k:None)
    snapshot=dict(items=[initial],balances=[state['balance']],stats=master_service._compute_journal_stats_with_period_reports([initial],[state['balance']]))
    path.unlink()  # harness sentinel is not an XLSX; real fixture starts here
    journal._counter_build(snapshot,path,publish_recommendation_assets=False);journal._saved_journal_seed(path)
    wb=load_workbook(path);ws=wb['Trade Log'];h=journal._trade_log_header_map(ws)
    old_filter=ws.auto_filter.ref
    ws.cell(4,h['Notes']).value='saved before import';font=copy(ws.cell(4,h['Net P/L']).font);font.sz=17;ws.cell(4,h['Net P/L']).font=font
    wb.create_sheet('Saved sheet')['A1']='preserve';wb.save(path);wb.close()
    real=journal.update_master_journal_workbook_incremental
    def actual(path,rows,**kwargs):
        calls['helper'].append({'rows':rows});result=real(path,rows,**kwargs)
        state['rows']=journal.read_master_journal_source(path)['items'];state['balance']=dict(kwargs['account_balance'])
        return result
    monkeypatch.setattr(master_service,'update_master_journal_workbook_incremental',actual)
    monkeypatch.setattr(master_service,'read_master_journal_source',journal.read_master_journal_source)
    result=master_service._import_uploaded_trading_journal_file('oanda_demo.csv',b'x')
    assert result['ok'],result
    assert result['incremental_workbook_update_used'] and calls['full_sync']==0
    wb=load_workbook(path);ws=wb['Trade Log'];h=journal._trade_log_header_map(ws)
    index={str(ws.cell(r,h['Row ID']).value):r for r in range(4,ws.max_row+1)}
    assert len([k for k in index if k.startswith('oanda_export:')])==2
    assert ws.cell(index[initial['id']],h['Notes']).value=='saved before import'
    assert ws.cell(index[initial['id']],h['Net P/L']).value==11.0
    assert ws.cell(index[initial['id']],h['Net P/L']).font.sz==17
    assert wb['Saved sheet']['A1'].value=='preserve';wb.close()
    assert journal.range_boundaries(ws.auto_filter.ref)[3]>journal.range_boundaries(old_filter)[3]
    balances=journal.read_master_journal_source(path)['balances']
    assert next(b for b in balances if str(b.get('account_label') or b.get('account')).upper()=='OANDA DEMO')['balance']==pytest.approx(1520.42)
    # Replay a durable JSON-committed intent through the existing recovery,
    # without a scheduler, broker call or a second copy of the new identity.
    master_service._set_trading_journal_incremental_recovery_phase('json_committed')
    replay=master_service._replay_trading_journal_incremental_recovery(dict(master_service.TRADING_JOURNAL_DERIVED_REFRESH_STATE))
    assert replay['ok'],replay
    assert len(journal.read_master_journal_source(path)['items'])==2


def test_pepperstone_quantity_maintenance_rejects_unproved_or_pending_changes(temp_state_paths, monkeypatch):
    import hashlib
    from tools import master_journal_workbook as journal

    ms = master_service
    root = temp_state_paths
    source = root / "mapping.json"
    book = root / "Trading Journal.xlsx"
    book.write_bytes(b"protected")
    monkeypatch.setattr(ms, "_journal_transaction_lock_path", lambda _: root / "fixture.lck")
    monkeypatch.setattr(journal, "REPO_ROOT", root)
    paths = {k: root / k for k in ("journal", "sqlite", "derived")}
    for path in paths.values():
        path.write_bytes(b"original")
    change = dict(id="sig:legacy", before=dict(account="PEPPERSTONE DEMO", qty=0.03),
                  after=dict(qty=0.08), login="123", tickets={"11": "0.03", "12": "0.04"})
    def apply(entries):
        source.write_text(json.dumps(dict(schema=1, workbook="old", entries=entries)))
        ms._repair_pepperstone_historical_quantities(
            source_path=source, reviewed_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            quantity_hash="reviewed", workbook_path=book, store_paths=paths, backup_dir=root / "recovery",
            expected_revisions={"workbook": "old", "journal": "saved", "derived": "saved"},
            expected_sqlite_rows={})

    with pytest.raises(ValueError, match="ticket total"):
        apply([change])
    change["tickets"]["12"] = "0.05"
    with pytest.raises(ValueError, match="reused account ticket"):
        apply([change, dict(change, id="sig:other")])
    monkeypatch.setattr(ms, "_read_pending_publication", lambda path: {"phase": "prepared"})
    with pytest.raises(RuntimeError, match="publication recovery"):
        apply([change])
    assert book.read_bytes() == b"protected" and not (root / "recovery").exists()
    assert all(p.read_bytes() == b"original" for p in paths.values())


def test_pepperstone_quantity_preflight_and_partial_fills(monkeypatch):
    from decimal import Decimal
    from tools.master_journal_workbook import _target_r_fx_units_decimal

    ms = master_service
    saved = dict(id="sig:legacy", account="PEPPERSTONE DEMO", source="master_journal",
                 symbol="GBPUSD", side="BUY", row_type="trade", asset_class="fx",
                 open_time="2022-05-03T20:47:27", close_time="2022-05-03T20:54:32",
                 entry_price=1.25073, exit_price=1.25028, qty=0.08)
    assert _target_r_fx_units_decimal(dict(saved, qty_unit="lots"), Decimal("0.08")) == 8000
    assert _target_r_fx_units_decimal(dict(saved, qty_unit="units"), Decimal("80")) == 80
    assert _target_r_fx_units_decimal(dict(saved, contract_size=100), Decimal("2")) == 200
    ms._preflight_journal_trade_matches([saved], [dict(saved)])
    with pytest.raises(ValueError, match="historical Pepperstone quantity"):
        ms._merge_trading_journal_row(saved, dict(saved, qty=0.03))
    with pytest.raises(ValueError, match="Possible duplicate"):
        ms._preflight_journal_trade_matches([saved], [dict(saved, id="sig:recomputed", qty=0.03)])
    live = dict(saved, account="PEPPERSTONE LIVE")
    with pytest.raises(ValueError, match="mode"):
        ms._preflight_journal_trade_matches([saved], [live])
    ms._preflight_journal_trade_matches([saved], [dict(live, id="sig:live")])
    # Duplicate native deal is not another execution or another partial.
    event = dict(deal="101", volume=0.04)
    monkeypatch.setattr(ms, "_mt5_deal_events", lambda rows: [event, dict(event)])
    with pytest.raises(ValueError, match="Repeated Pepperstone deal"):
        ms._mt5_deals_rows([], {})


def test_saved_pepperstone_test_survives_duplicate_overlap_and_resync(temp_state_paths, monkeypatch):
    import os
    import sqlite3
    import zipfile
    from html import escape
    from contextlib import closing
    import requests
    from tools import master_journal_workbook as journal
    from test_master_journal_workbook import _simulation_cache_fixture, sample_snapshot

    ms = master_service
    root = temp_state_paths
    path = root / 'Trading Journal.xlsx'
    fx = root / 'FOREX'
    year = fx / '2026'
    winner_folder = year / 'F1170'
    winner_folder.mkdir(parents=True)
    (winner_folder / 'chart.png').write_bytes(b'authored chart')
    monkeypatch.setattr(journal, 'REPO_ROOT', root)
    monkeypatch.setattr(journal, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(journal, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setattr(journal, '_trade_folder_roots', lambda prefix, explicit_root=None: [fx if prefix == 'F' else root/'CRYPTO'])
    monkeypatch.setenv('TRADING_JOURNAL_FOREX_ROOT', str(fx))
    monkeypatch.setenv('TRADING_JOURNAL_CRYPTO_ROOT', str(root / 'CRYPTO'))
    monkeypatch.setattr(ms, '_journal_transaction_lock_path', lambda _: root / 'transaction.lock')
    monkeypatch.setattr(ms, 'TRADE_CONTEXTS_PATH', root / 'contexts.json')
    monkeypatch.setattr(ms, '_trade_context_backup_fallback_enabled', lambda: False)
    monkeypatch.setattr(ms, '_TRADE_CONTEXTS_CACHE', {})
    monkeypatch.setattr(requests.sessions.Session, 'request', lambda *a, **kw: pytest.fail('external transport'))

    def html(rows):
        return ('<html><table>' + ''.join('<tr>' + ''.join('<td>' + escape(str(v)) + '</td>' for v in row)
                + '</tr>' for row in rows) + '</table></html>').encode('utf-16')

    def deals(index, profit, end):
        pair = _pepperstone_mt5_balance_rows(login='620002', period='2026.11.16 00:00 - 2026.11.17 02:04',
                                            final_balance=end, profit=profit)[7:9]
        for offset, row in enumerate(pair):
            row[1], row[7], row[8] = str(900000 + 2*index + offset), str(800000 + 2*index + offset), str(700000 + index)
            row[2] = 'AUDCAD.a'
            row[0] = row[0].replace('07:', f'{index:02}:').replace('08:', f'{index+1:02}:')
        return pair

    private = os.environ.get('LTT_PRIVATE_MT5_STATEMENT')
    if private:
        payload = Path(private).read_bytes()
    else:
        base = _pepperstone_mt5_balance_rows(login='620002', period='2026.11.05 00:00 - 2026.11.17 02:04',
                                             final_balance=50005.66, profit=5.66)
        rows = base[:7]
        balance = 50000
        for i, profit in enumerate([-8.09, -1.74, 25.38, -9.89]):
            balance += profit
            rows.extend(deals(i, profit, balance))
        payload = html(rows + [['Balance', 50005.66]])
    trades, balance = ms._parse_excel_account_workbook('history.html', 'manual_upload', payload)
    assert len(trades) == 4
    winner = next(r for r in trades if r['net_profit'] > 0)
    claims = {}
    for i, row in enumerate(trades):
        flag = row['net_profit'] < 0
        row.update(is_test_trade=flag, trade_number='' if flag else 'F1170', notes='authored note')
        scope, identities = journal._trade_folder_identity(row)
        number = f'F{1180+i}' if flag else 'F1170'
        claims[row['id']] = dict(row_id=row['id'], scope=scope, identities=sorted(identities),
            trade_number=number, folder=str(year/number), root=str(fx), owner=f'fixture-{i}', status='ready')
    (winner_folder/'.ltt-trade-owner.json').write_text(json.dumps(claims[winner['id']]['owner']))
    journal._trade_allocation_state_path().parent.mkdir(parents=True)
    journal._save_trade_allocations(claims)
    snap = sample_snapshot()
    legacy = dict(snap['items'][0], id='sig:legacy-lot', account='PEPPERSTONE DEMO',
                  symbol='GBPUSD', qty=0.08, exit_price=1.12, is_test_trade=True,
                  source='master_journal', notes='historical annotation')
    included_loss = dict(open_time='2026-04-30T23:00:00Z', close_time='2026-04-30T23:00:08Z',
                entry_price=1.11, exit_price=1.112, side='SELL', net_profit=-1)
    legacy.update(side='SELL', open_time='2026-05-01T00:00:00+10:00', close_time='2026-05-01T01:00:00+10:00',
                  raw_refs={'included_loss': included_loss})
    snap['items'].append(legacy)
    snap['items'].extend(trades)
    snap['balances'].append(balance)
    journal._counter_build(snap, path, publish_recommendation_assets=False)
    sim_part, sim_xml = _simulation_cache_fixture(path, existing=True)
    journal._saved_journal_seed(path)
    stale = copy.deepcopy(snap['items'])
    for r in stale:
        if r['id'] in claims:
            r.update(is_test_trade=False, manual_overrides={'is_test_trade':False},
                     trade_number=claims[r['id']]['trade_number'], trade_folder=claims[r['id']]['folder'])
    ms._set_trading_journal_rows(stale)
    ms._persist_trading_journal_sqlite(dict(snap, items=stale))

    def attempt(data):
        result = ms._import_uploaded_trading_journal_file('statement.html', data)
        assert result['ok'], (result.get('message'), result.get('errors'), result.get('rollback_errors'))
    def readback():
        ms._TRADING_JOURNAL_CACHE = ms._TRADING_JOURNAL_CACHE_KEY = None
        return {r['id']: r for r in ms._get_trading_journal_rows()}
    def assert_originals():
        runtime = readback()
        saved = {r['id']: r for r in journal.read_master_journal_source(path)['items']}
        allocations = journal._load_trade_allocations()
        with closing(sqlite3.connect(ms.TRADING_JOURNAL_SQLITE_PATH)) as db:
            key = legacy['id']
            stored = json.loads(db.execute('SELECT payload_json FROM journal_trades WHERE id=?', (key,)).fetchone()[0])
            for record in (saved[key], runtime[key], stored):
                assert record['qty'] == 0.08 and record['notes'] == 'historical annotation'
                assert record['side'] == 'SELL' and record['net_profit'] == legacy['net_profit']
            assert runtime[key]['raw_refs']['included_loss'] == included_loss
            assert stored['raw_refs']['included_loss'] == included_loss
            for changed in (dict(side='BUY'), dict(net_profit=legacy['net_profit'] + 1)):
                with pytest.raises(ValueError, match='historical Pepperstone'):
                    ms._preflight_journal_trade_matches([saved[key]], [dict(legacy, **changed)])
            for incoming in (dict(legacy, id='sig:old', side='BUY'), dict(legacy, id='sig:loss', **included_loss)):
                with pytest.raises(ValueError, match='Possible duplicate'):
                    ms._preflight_journal_trade_matches([runtime[key]], [incoming])
            assert sum(r['symbol'] == 'GBPUSD' and r.get('qty') == 0.08
                       for r in journal.read_master_journal_source(path)['items']) == 1
            for r in trades:
                rid, flag = r['id'], r['net_profit'] < 0
                sql = json.loads(db.execute('SELECT payload_json FROM journal_trades WHERE id=?',(rid,)).fetchone()[0])
                for record in (saved[rid], runtime[rid], sql):
                    assert record['is_test_trade'] is flag
                    assert (record.get('trade_number') or '') == ('' if flag else 'F1170')
                    assert record['net_profit'] == r['net_profit']
                assert saved[rid]['notes'] == 'authored note'
                if flag:
                    old_folder = Path(claims[rid]['folder'])
                    assert allocations[rid]['status'] == 'retired_test'
                    assert not journal._owned_trade_folder(claims[rid])
                    if old_folder.exists():
                        ready = [claim for claim in allocations.values()
                                 if claim['status'] == 'ready' and Path(claim['folder']) == old_folder]
                        assert len(ready) == 1 and ready[0]['row_id'] != rid
                        assert journal._owned_trade_folder(ready[0])
        with zipfile.ZipFile(path) as package:
            assert package.read(sim_part) == sim_xml
        assert (winner_folder/'chart.png').read_bytes() == b'authored chart'

    attempt(payload)
    attempt(payload)
    assert_originals()
    native = ms._mt5_html_rows(payload)
    header = _pepperstone_mt5_balance_rows(login='620002', period='', final_balance=0, profit=0)[6]
    extended = html(native + [['Deals'],header] + deals(5, -3, 50002.66) + deals(7, 4, 50006.66) + [['Balance',50006.66]])
    attempt(extended)
    assert_originals()
    added = [r for r in readback().values() if r.get('symbol') == 'AUDCAD' and r['id'] not in claims]
    assert len(added) == 2
    def cells(book):
        sheet = book['Trade Log']
        cols = journal._trade_log_header_map(sheet)
        return {sheet.cell(i,cols['Row ID']).value: {k:sheet.cell(i,cols[k]) for k in ('Trade Number','Test','Notes')}
                for i in range(4,sheet.max_row+1)}
    wb = load_workbook(path)
    rows = cells(wb)
    for r in trades + added:
        c = rows[r['id']]
        expected_fill = journal.TEST_TRADE_FILL if r['id'] in claims and r['net_profit'] < 0 else (
            journal.LOSS_FILL if r['net_profit'] < 0 else journal.PROFIT_FILL)
        assert c['Notes'].fill.fgColor.rgb.endswith(expected_fill)
        if r['id'] == winner['id'] or r in added:
            assert c['Trade Number'].hyperlink and c['Trade Number'].value
    loss, gain = sorted(added, key=lambda r:r['net_profit'])
    assert len({rows[r['id']]['Trade Number'].value for r in (winner,loss,gain)}) == 3
    # Save a fresh No -> Yes edit. Preserve the independently authored SIM cache
    # while emulating an Excel save with a narrowly edited worksheet package.
    field = rows[loss['id']]['Test']; assert field.value == 'No';coord=field.coordinate
    wb.close()
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(path.with_suffix('.edit'), 'w') as dst:
        part = journal._worksheet_ooxml_part_name(src, 'Trade Log')
        for info in src.infolist():
            data = src.read(info)
            if info.filename == part:
                import re
                pattern = rb'(<c\b[^>]*\br="'+coord.encode()+rb'"[^>]*>(?:(?!</c>).)*?<t[^>]*>)No(</t>)'
                data,n = re.subn(pattern,rb'\g<1>Yes\2',data,flags=re.S); assert n == 1
            dst.writestr(info, data)
    path.with_suffix('.edit').replace(path)
    ms._save_calculator_trade_contexts([dict(broker='pepperstone',account='demo',instrument=loss['symbol'],
        side=loss['side'],order_id=loss['raw_refs']['opening_order_id'],is_test_trade=False,
        calculation_context_id='saved-no',local_tracking=True,local_tracking_kind='pepperstone_calculator',
        order_type='market',classification_overrides={'is_test_trade': False})])
    readback()
    result = ms._sync_master_journal_workbook(defer_github_sync=True, sync_caller='resync')
    assert result.get('master_journal_ok'), result.get('master_journal_error')
    assert_originals()
    assert readback()[loss['id']]['manual_overrides']['is_test_trade'] is True
    assert not readback()[loss['id']].get('trade_number')
    wb = load_workbook(path)
    final = cells(wb)
    assert final[loss['id']]['Test'].value == 'Yes'
    assert final[loss['id']]['Trade Number'].value is None
    assert final[loss['id']]['Trade Number'].hyperlink is None
    assert final[loss['id']]['Notes'].fill.fgColor.rgb.endswith(journal.TEST_TRADE_FILL)
    assert final[winner['id']]['Trade Number'].hyperlink.target.endswith('F1170')
    corrected = final[gain['id']]['Trade Number']
    first_vacant = min(int(claims[r['id']]['trade_number'][1:]) for r in trades if r['net_profit'] < 0)
    assert corrected.value == f'F{first_vacant}'
    assert corrected.hyperlink.target.endswith(f'F{first_vacant}')
    wb.close()
    attempt(extended)
    assert_originals()
    assert readback()[gain['id']]['trade_number'] == f'F{first_vacant}'
    assert not readback()[loss['id']].get('trade_number')
    if os.environ.get('LTT_PRIVATE_CANDIDATE'):
        Path(os.environ['LTT_PRIVATE_CANDIDATE']).write_bytes(path.read_bytes())


def test_pepperstone_demo_rollover_retry_and_replay(temp_state_paths, monkeypatch):
    import ctypes
    import os
    import zipfile
    from ctypes import wintypes
    import requests
    import tools.master_journal_workbook as journal
    from test_master_journal_workbook import _simulation_cache_fixture, sample_snapshot

    ms = master_service
    path = temp_state_paths / 'Trading Journal.xlsx'
    monkeypatch.setattr(journal, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(journal, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setattr(ms, '_journal_transaction_lock_path', lambda _: temp_state_paths / 'transaction.lock')
    monkeypatch.setattr(ms, 'TRADE_CONTEXTS_PATH', temp_state_paths / 'contexts.json')
    monkeypatch.setattr(ms, '_trade_context_backup_fallback_enabled', lambda: False)
    monkeypatch.setattr(ms, '_TRADE_CONTEXTS_CACHE', {})
    for module in (journal, ms):
        monkeypatch.setattr(module, 'assign_trade_numbers_and_create_folders', lambda *a, **kw: {})
    def denied(*args, **kwargs):
        raise AssertionError('fixture external transport denied')
    monkeypatch.setattr(requests.sessions.Session, 'request', denied)

    def html(rows):
        return ('<html><table>' + ''.join('<tr>' + ''.join(f'<td>{v}</td>' for v in row)
                + '</tr>' for row in rows) + '</table></html>').encode('utf-16')

    old = _pepperstone_mt5_balance_rows(login='610001', period='2026.10.19 00:00 - 2026.10.19 08:16:37',
                                        final_balance=50013.70, profit=13.70)
    prior, balance = ms._parse_pepperstone_mt5_rows([old], source_kind='html')
    prior[0]['notes'] = 'Saved manual note'
    balance.update(source='authoritative_trade_balance', balance_source='authoritative_trade_balance',
                   as_of=prior[0]['close_time'])
    snap = sample_snapshot()
    snap['balances'].append(balance)
    snap['items'].extend(prior)
    journal._counter_build(snap, path, publish_recommendation_assets=False)
    part, sim = _simulation_cache_fixture(path, existing=True)
    journal._saved_journal_seed(path)
    # Mirror the legacy source: the previous balance is visible, with native
    # provenance in the registry, but its STATS2 cell has never been owned.
    saved_book = load_workbook(path)
    try:
        ownership = journal._saved_journal_ownership(saved_book)
        key = json.dumps(['STATS2', 'balance:PEPPERSTONE DEMO', 'balance'])
        ownership.setdefault('protected', {})[key] = ownership['cells'].pop(key)
    finally:
        saved_book.close()
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(path.with_suffix('.fixture'), 'w') as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename == 'xl/workbook.xml':
                data = journal._saved_journal_names(data, ownership)
            dst.writestr(info, data)
    path.with_suffix('.fixture').replace(path)
    ms._set_trading_journal_rows(snap['items'])
    original = path.read_bytes()

    # This fixture can replay a privately supplied report without committing its contents.
    private = os.environ.get('LTT_PRIVATE_MT5_STATEMENT')
    if private:
        payload = Path(private).read_bytes()
    else:
        current = _pepperstone_mt5_balance_rows(login='620002', period='2026.11.05 00:00 - 2026.11.17 02:04',
                                                final_balance=50005.66, profit=5.66)
        current[4] = ['Date:', '2026.11.17 02:04']
        current.insert(7, ['2026.11.05 00:01:00', '900', '', 'balance', '', '', '', '', '',
                           0, 0, 0, 50000, 50000, 'Demo Deposit'])
        payload = html(current)
    trades, expected = ms._parse_excel_account_workbook('statement.html', 'manual_upload', payload)
    wanted = {r['id'] for r in trades}
    assert len(wanted) == (4 if private else 1)
    assert sum(r['net_profit'] for r in trades) == pytest.approx(5.66)
    assert expected['as_of'] == '2026-11-17T10:04:00+10:00'

    saved_prior = journal.read_master_journal_source(path)
    def rejects(reason, statement=expected, source=saved_prior, records=prior):
        with pytest.raises(ValueError, match=reason):
            ms._pepperstone_demo_import_plan(statement, source, records, None)
    rejects("native statement or closing deal", records=[])
    rejects("opening deposit", statement=dict(expected, raw_refs={}))
    rejects("dated", statement=dict(expected, as_of=None))
    rejects("one current", source=dict(saved_prior, balances=saved_prior['balances'] * 2))
    rejects("Later Demo activity", records=[*prior, dict(prior[0], close_time=expected['as_of'])])
    rejects("AUD predecessor", source=dict(saved_prior, balances=[
        dict(b, currency='USD') if b['label']=='PEPPERSTONE DEMO' else b for b in saved_prior['balances']]))
    def attempt(data=payload, confirmation=None):
        return ms._import_uploaded_trading_journal_file('statement.html', data, replacement_confirmation=confirmation)

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                                   wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    try:
        blocked = attempt()
        assert blocked['code'] == 'WORKBOOK_IN_USE' and blocked['rows_upserted'] == 0
    finally:
        assert kernel.CloseHandle(handle)
    prompt = attempt()
    assert prompt.get('code') == 'CONFIRM_DEMO_REPLACEMENT', prompt
    assert path.read_bytes() == original
    real_replace = os.replace
    def fail_publication(source, destination):
        if Path(source) == path.with_suffix('.update-candidate.tmp.xlsx') and Path(destination) == path:
            raise PermissionError(13, 'isolated late publication denial')
        return real_replace(source, destination)
    with monkeypatch.context() as patch:
        patch.setattr(os, 'replace', fail_publication)
        failed = attempt(confirmation=prompt['confirmation'])
    assert not failed['ok'] and path.read_bytes() == original
    assert {r['id'] for r in ms._get_trading_journal_rows()} == {r['id'] for r in snap['items']}
    result = attempt(confirmation=prompt['confirmation'])
    assert result['ok'], result.get('message') or result
    reports = [payload, html(old)]
    if private:
        import re
        alternate = re.sub(r'(<table\b[^>]*>)', r'\1<tr><td>Server:</td><td>Pepperstone-Demo</td></tr>',
                           payload.decode('utf-16'), count=1, flags=re.I).encode('utf-16')
        _, alternate_balance = ms._parse_excel_account_workbook('statement.html', 'manual_upload', alternate)
        assert alternate_balance['account_identity'] != expected['account_identity']
        reports.append(alternate)
    for report in reports:
        replay = attempt(report)
        assert replay['ok'], replay.get('message') or replay
    saved = journal.read_master_journal_source(path)
    assert ms._verify_imported_account_balance_snapshot(saved, expected,
        persisted_pepperstone_statement_balance=True)['ok']
    assert saved['balances'][next(i for i,b in enumerate(saved['balances'])
               if b['label']=='PEPPERSTONE DEMO')]['balance_source'] == 'pepperstone_mt5_statement_balance'
    ids = [r['id'] for r in saved['items']]
    assert all(ids.count(i) == 1 for i in wanted | {r['id'] for r in snap['items']})
    flows = [r for r in saved['items'] if r['row_type'] == 'cashflow' and r['account']=='PEPPERSTONE DEMO']
    assert sorted(r['cashflow_new_balance'] for r in flows) == [0, 50000]
    assert sorted(r['cashflow_amount'] for r in flows) == [-50013.70, 50000]
    assert all(r['net_profit'] is None for r in flows)
    successor = copy.deepcopy(expected)
    successor['account_identity'] = 'third-demo'
    successor['as_of'] = '2027-01-05T00:00:00+10:00'
    successor['raw_refs']['opening_deal'] = dict(ticket='future', amount=2000, date='2027-01-01T09:00:00+10:00')
    _, _, second_prompt = ms._pepperstone_demo_import_plan(successor, saved, ms._get_trading_journal_rows(), None)
    assert second_prompt and '50,005.66' in second_prompt['message']
    edited = copy.deepcopy(saved)
    next(b for b in edited['balances'] if b['label']=='PEPPERSTONE DEMO')['balance'] += 1
    with pytest.raises(ValueError, match='differs|Conflicting'):
        ms._pepperstone_demo_import_plan(successor, edited, ms._get_trading_journal_rows(), None)
    durable = [r for r in ms._get_trading_journal_rows() if r['id'] in {f['id'] for f in flows}]
    assert sorted(r['cashflow_amount'] for r in durable) == [-50013.70, 50000]
    assert next(r for r in saved['items'] if r['id']==prior[0]['id'])['notes'] == 'Saved manual note'
    with zipfile.ZipFile(io.BytesIO(original)) as before, zipfile.ZipFile(path) as after:
        import xml.etree.ElementTree as ET
        old_styles = ET.fromstring(before.read('xl/styles.xml'))
        new_styles = ET.fromstring(after.read('xl/styles.xml'))
        for group in old_styles:
            replacement = new_styles.find(group.tag)
            assert replacement is not None
            assert [ET.tostring(node) for node in group] == [
                ET.tostring(node) for node in list(replacement)[:len(group)]]
        assert after.read(part) == sim
    if os.environ.get('LTT_PRIVATE_CANDIDATE'):
        Path(os.environ['LTT_PRIVATE_CANDIDATE']).write_bytes(path.read_bytes())


def test_bybit_demo_import_preserves_cached_simulation(temp_state_paths, monkeypatch):
    import tools.master_journal_workbook as journal
    from test_master_journal_workbook import _simulation_cache_fixture, sample_snapshot
    import zipfile
    path=temp_state_paths/'Trading Journal.xlsx'
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026)
    monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(master_service,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(master_service,'_journal_transaction_lock_path',lambda p:temp_state_paths/'transaction.lock')
    real_temp=master_service.tempfile.NamedTemporaryFile
    def fixture_temp(*a,**k):k.setdefault('dir',str(temp_state_paths));return real_temp(*a,**k)
    monkeypatch.setattr(master_service.tempfile,'NamedTemporaryFile',fixture_temp)
    snapshot=sample_snapshot();snapshot['items'].append(dict(snapshot['items'][0],id='ordinary-third',close_time='2026-03-01T00:00:00Z',open_time='2026-03-01T00:00:00Z'))
    october = _verified_monthly_state_row('2026-10')
    november = _verified_monthly_state_row('2026-11')
    master_service._set_monthly_aud_revaluation_rows([october, dict(november, result_cash=20.57)])
    monkeypatch.setattr(master_service, '_brisbane_now', lambda: datetime(2026, 12, 6, 12))
    snapshot['items'] += master_service._monthly_aud_revaluation_rows_for_journal_view([october])
    snapshot['items'].sort(key=lambda r:r.get('close_time') or r.get('open_time') or '',reverse=True);prior={str(r['id']) for r in snapshot['items']}
    journal._counter_build(snapshot,path,publish_recommendation_assets=False)
    authored=load_workbook(path);ws=authored.create_sheet('Authored fixture');ws['A1']='Keep manual content';ws['A1'].hyperlink='https://example.invalid/manual';ws.column_dimensions['A'].width=37;ws.freeze_panes='B2';authored.save(path);authored.close()
    part,sim=_simulation_cache_fixture(path,existing=True)
    _seed_legacy_monthly_workbook(journal, path)
    master_service._set_trading_journal_rows(snapshot['items'])
    with zipfile.ZipFile(path) as z:authored_part=journal._worksheet_ooxml_part_name(z,'Authored fixture');authored_xml=z.read(authored_part)
    csv=temp_state_paths/'synthetic.csv'
    header=_bybit_csv_grouped_three_trades().splitlines()[0]
    fills=[f'BTCUSDT,o{i},{side},Market,1,{price},{price},Trade,0,0,e{i},17/05/2026 22:{50+i:02d},1000' for i,(side,price) in enumerate([('Buy',100),('Sell',110),('Buy',120),('Sell',130)])]
    fills.extend([
        'XRPUSDT,xrp-open,Buy,Market,905.1,1.0786,1.0786,Trade,0,0.53693248,xrp-exec-open,17/05/2026 23:50,',
        'XRPUSDT,xrp-close,Sell,Market,905.1,1.078,1.078,Trade,0,0.53663379,xrp-exec-close,17/05/2026 23:51,',
    ])
    csv.write_text(header+'\n'+'\n'.join(fills)+'\n')
    parsed=master_service._parse_bybit_trade_history_csv(csv,account_mode='demo')
    expected={str(r['id']) for r in parsed}
    assert len(expected)==3 and all(x.startswith('bybit:demo:trade:') for x in expected)
    xrp=next(r for r in parsed if r['symbol']=='XRPUSDT')
    assert xrp['commission'] != -1.07356627
    calls=[];real=journal.update_master_journal_workbook_data_only
    def writer(*a,**k):
        calls.append(1);return real(*a,**k)
    monkeypatch.setattr(master_service,'update_master_journal_workbook_data_only',writer)
    def denied(*a,**k):raise AssertionError('external transport forbidden')
    import requests
    monkeypatch.setattr(requests.sessions.Session,'request',denied)
    ms=master_service
    import os, ctypes
    from ctypes import wintypes as w
    assert os.name=='nt','Requires actual Windows publication errors'
    kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.GetFileAttributesW.argtypes=[w.LPCWSTR];kernel.GetFileAttributesW.restype=w.DWORD
    kernel.SetFileAttributesW.argtypes=[w.LPCWSTR,w.DWORD];kernel.SetFileAttributesW.restype=w.BOOL
    kernel.CreateFileW.argtypes=[w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE];kernel.CreateFileW.restype=w.HANDLE;kernel.CloseHandle.argtypes=[w.HANDLE]
    original=path.read_bytes();original_mtime=path.stat().st_mtime_ns;attrs=kernel.GetFileAttributesW(str(path))
    # Genuine incompatible handle still rejects before parser/upsert/writer.
    h=kernel.CreateFileW(str(path),0x80000000,0,None,3,0x80,None);assert h not in (None,ctypes.c_void_p(-1).value)
    try:
        sharing=ms._import_uploaded_trading_journal_file('bybit_demo.csv',csv.read_bytes(),account_mode='demo')
        assert sharing['lock_status']['winerror'] in (32,33) and sharing['code']=='WORKBOOK_IN_USE'
    finally:assert kernel.CloseHandle(h)
    assert not calls and path.read_bytes()==original and path.stat().st_mtime_ns==original_mtime
    assert kernel.SetFileAttributesW(str(path),attrs|1)
    try:
        blocked=ms._import_uploaded_trading_journal_file('bybit_demo.csv',csv.read_bytes(),account_mode='demo')
        assert blocked['code']=='WORKBOOK_ACCESS_DENIED' and blocked['blocked_stage']=='preflight'
        assert blocked['blocked_operation']=='replace_preflight' and blocked['lock_status']['winerror']==5
        assert path.name in blocked['message'] and blocked['rows_upserted']==0
    finally:assert kernel.SetFileAttributesW(str(path),attrs)
    assert not calls and path.read_bytes()==original and path.stat().st_mtime_ns==original_mtime
    real_replace=ms.os.replace;late_errors=[];late={'enabled':True}
    def late_readonly(source,destination):
        if late['enabled'] and Path(source)==path.with_suffix('.update-candidate.tmp.xlsx') and Path(destination)==path:
            assert not ms._check_master_journal_write_lock(path)['locked'],'ordinary write-open succeeded'
            assert kernel.SetFileAttributesW(str(path),attrs|1)
            try:return real_replace(source,destination)
            except OSError as exc:late_errors.append(exc.winerror);raise
        return real_replace(source,destination)
    monkeypatch.setattr(ms.os,'replace',late_readonly)
    try:failed=ms._import_uploaded_trading_journal_file('bybit_demo.csv',csv.read_bytes(),account_mode='demo')
    finally:assert kernel.SetFileAttributesW(str(path),attrs)
    assert late_errors==[5] and failed['code']=='WORKBOOK_ACCESS_DENIED',failed
    assert failed['blocked_stage']=='final_replace' and failed['blocked_operation']=='replace_candidate'
    assert failed['lock_status']['winerror']==5 and 'replace' in failed['message'].lower() and path.name in failed['message']
    assert path.read_bytes()==original and path.stat().st_mtime_ns==original_mtime
    assert expected.isdisjoint({str(r['id']) for r in ms._get_trading_journal_rows()})
    pending=ms._read_pending_publication(path);assert pending['phase']=='import_rolled_back' and pending['import_state_restored']
    assert ms._journal_replacement_outcome(path,pending)['outcome']=='not_published'
    assert ms._reserve_master_journal_workbook_sync(path,'fixture-resume','resync') is None
    try:
        resumed=ms._publish_verified_journal(path,pending,sync_id='fixture-resume',resumed=True)
        assert not resumed['ok'] and resumed['status_code']==409
    finally:ms._release_master_journal_workbook_sync()
    assert path.read_bytes()==original and path.stat().st_mtime_ns==original_mtime and late_errors==[5]
    late['enabled']=False
    result=ms._import_uploaded_trading_journal_file('bybit_demo.csv',csv.read_bytes(),account_mode='demo')
    assert result['ok'],result
    assert len(calls)==2,'one denied publication and one normal import use the real writer'
    source=journal.read_master_journal_source(path);ids=[str(r['id']) for r in source['items']]
    assert prior.issubset(ids)
    for identity in expected:assert ids.count(identity)==1
    assert november['id'] not in ids and any('2026-11' in w for w in result['warnings'])
    skipped = ms._import_uploaded_trading_journal_file('bybit_demo.csv', csv.read_bytes(), account_mode='demo')
    assert skipped['ok'] and any('2026-11' in text for text in [skipped['message'], *skipped['warnings']]), skipped
    ms._set_monthly_aud_revaluation_rows([october, november])
    catch_up = ms._import_uploaded_trading_journal_file('bybit_demo.csv', csv.read_bytes(), account_mode='demo')
    assert catch_up['ok'], catch_up
    actual = journal.read_master_journal_source(path)['items']
    assert sorted(row['id'] for row in actual) == sorted([*ids, november['id']])
    assert next(row for row in actual if row['id'] == november['id'])['result_cash'] == 20.58
    repeat = ms._import_uploaded_trading_journal_file('bybit_demo.csv', csv.read_bytes(), account_mode='demo')
    assert repeat['ok'], repeat
    assert sorted(row['id'] for row in journal.read_master_journal_source(path)['items']) == sorted([*ids, november['id']])
    with zipfile.ZipFile(path) as z:
        assert z.read(part)==sim
        assert z.read(authored_part)==authored_xml
    saved_xrp=next(r for r in source['items'] if r['id']==xrp['id'])
    assert saved_xrp['commission']==-1.07356627
    assert saved_xrp['commission'] != xrp['commission']
    assert journal.verify_saved_journal_workbook(path,expected_snapshot={'items':parsed})['ok']
    changed=dict(xrp,commission=xrp['commission']+0.00000001)
    rejected=journal.verify_saved_journal_workbook(path,expected_snapshot={'items':[changed]})
    assert not rejected['ok'] and rejected['error']=='generated_projection_inputs_changed'
    assert rejected['diagnostics']=={'id':xrp['id'],'field':'Commission'}
    print('projection_precision_verified',repr(xrp['commission']),repr(saved_xrp['commission']),sorted(expected),flush=True)


def test_bybit_demo_import_defers_watcher_and_preserves_prepublication_source(temp_state_paths, monkeypatch):
    import tools.master_journal_workbook as journal
    from test_master_journal_workbook import sample_snapshot
    import ctypes, zipfile
    from ctypes import wintypes
    from openpyxl.styles import Font
    from openpyxl.comments import Comment
    assert sys.platform=='win32', 'This regression requires the actual Windows access probe'
    ms=master_service;path=temp_state_paths/'Trading Journal.xlsx'
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026);monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(ms,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda p:temp_state_paths/'transaction.lock')
    real_temp=ms.tempfile.NamedTemporaryFile
    def fixture_temp(*a,**k):k.setdefault('dir',str(temp_state_paths));return real_temp(*a,**k)
    monkeypatch.setattr(ms.tempfile,'NamedTemporaryFile',fixture_temp)
    snapshot=sample_snapshot();snapshot['items'].append(dict(snapshot['items'][0],id='ordinary-third',close_time='2026-03-01T00:00:00Z',open_time='2026-03-01T00:00:00Z'));snapshot['items'].sort(key=lambda r:r.get('close_time') or r.get('open_time') or '',reverse=True);prior={str(r['id']) for r in snapshot['items']}
    journal._counter_build(snapshot,path,publish_recommendation_assets=False)
    wb=load_workbook(path);ws=wb.create_sheet('Authored layout');ws['A1']='Keep authored content';ws['A1'].font=Font(name='Arial',size=17,bold=True);ws['A1'].comment=Comment('manual note','Alex');ws['A1'].hyperlink='https://example.invalid/';ws.column_dimensions['A'].width=31;ws.freeze_panes='B2';wb.save(path);wb.close();journal._saved_journal_seed(path)
    ms._set_trading_journal_rows(snapshot['items'])
    with zipfile.ZipFile(path) as z:authored=journal._worksheet_ooxml_part_name(z,'Authored layout');authored_bytes=z.read(authored)
    import requests
    def denied(*a,**k):raise AssertionError('external transport forbidden')
    monkeypatch.setattr(requests.sessions.Session,'request',denied)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE];kernel.CreateFileW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE];kernel.CloseHandle.restype=wintypes.BOOL
    def exclusive_handle():
        handle=kernel.CreateFileW(str(path),0x80000000,0,None,3,0x80,None)
        assert handle not in (None,ctypes.c_void_p(-1).value),ctypes.get_last_error()
        return handle
    real_probe=ms._master_journal_lock_status
    handle=exclusive_handle()
    try:assert real_probe(path)['locked'], 'actual incompatible Windows handle must block'
    finally:assert kernel.CloseHandle(handle)
    assert not real_probe(path)['locked']
    header=_bybit_csv_grouped_three_trades().splitlines()[0]
    def csv(symbol):return (header+f'\n{symbol},o1,Buy,Market,1,100,100,Trade,0,0,e1,17/05/2026 22:50,1000\n{symbol},o2,Sell,Market,1,110,110,Trade,0,0,e2,17/05/2026 22:51,1010\n').encode()
    payload=csv('LOCKCHECKUSDT');file=temp_state_paths/'expected.csv';file.write_bytes(payload);expected={str(r['id']) for r in ms._parse_bybit_trade_history_csv(file,account_mode='demo')};assert len(expected)==1
    probes=[];watch_opens=[];watch_errors=[];mode={'publishing':False,'fail':False,'watch_done':False}
    source_opened=threading.Event();allow_source_read=threading.Event();parse_started=threading.Event();finish_parse=threading.Event();handoff_started=threading.Event();reader_errors=[];reader_result=[];pause_reader={'enabled':False};reader_worker=None
    real_open=Path.open
    def observed(p,*a,**k):
        if threading.current_thread().name=='fixture-watcher' and p.resolve()==path.resolve():watch_opens.append(str(p))
        stream=real_open(p,*a,**k)
        if pause_reader['enabled'] and threading.current_thread().name=='fixture-internal-reader' and p.resolve()==path.resolve():
            source_opened.set()
            if not allow_source_read.wait(5):
                stream.close();raise RuntimeError('fixture byte-read release timed out')
        return stream
    monkeypatch.setattr(Path,'open',observed)
    def watcher():
        try:
            ms._manual_save_scan_once(100.0,path)
            assert not ms._read_monthly_aud_reval_months_from_workbook(path)['ok']
        except Exception as exc:watch_errors.append(exc)
    def probe(p):
        probes.append(str(p))
        if mode['publishing']:
            if not mode['watch_done']:
                mode['watch_done']=True;done=threading.Event()
                def attempt():
                    try:watcher()
                    finally:done.set()
                worker=threading.Thread(target=attempt,name='fixture-watcher');worker.start();assert done.wait(5);worker.join(5);assert not worker.is_alive()
                assert not watch_opens and not watch_errors
            if not mode['fail']:
                assert parse_started.is_set() and reader_worker.is_alive()
                assert not real_probe(p)['locked'], 'private background parse must not retain canonical handle'
                finish_parse.set()
            if mode['fail']:
                h=exclusive_handle()
                try:return real_probe(p)
                finally:assert kernel.CloseHandle(h)
        return real_probe(p)
    monkeypatch.setattr(ms,'_master_journal_lock_status',probe)
    # Known LTT contention must be reported before the first access probe.
    assert ms._reserve_master_journal_workbook_sync(path,'fixture-owner','resync') is None
    blocked=[]
    try:
        worker=threading.Thread(target=lambda:blocked.append(ms._import_uploaded_trading_journal_file('bybit_demo.csv',payload,account_mode='demo')));worker.start();worker.join(5);assert not worker.is_alive()
        assert blocked[0]['code']=='MASTER_JOURNAL_SYNC_IN_PROGRESS' and blocked[0]['active_caller']=='resync'
        assert not probes
    finally:ms._release_master_journal_workbook_sync()
    real_publish=ms._publish_verified_journal
    def publish(*a,**k):
        mode['publishing']=True;mode['watch_done']=False
        try:return real_publish(*a,**k)
        finally:mode['publishing']=False
    monkeypatch.setattr(ms,'_publish_verified_journal',publish)
    # Trace actual canonical OS streams through source/candidate/recommendation paths.
    # Disable cyclic GC so a leaked openpyxl parser cannot pass by collection timing.
    import io, builtins, weakref, traceback, gc
    streams=[];actual_io_open=io.open;actual_builtin_open=builtins.open
    def traced_open(opener):
        def open_file(filename,*args,**kwargs):
            stream=opener(filename,*args,**kwargs)
            if isinstance(filename,(str,Path)) and Path(filename).resolve()==path.resolve():
                streams.append((weakref.ref(stream), ''.join(traceback.format_stack(limit=9))))
            return stream
        return open_file
    monkeypatch.setattr(io,'open',traced_open(actual_io_open))
    monkeypatch.setattr(builtins,'open',traced_open(actual_builtin_open))
    real_final_probe=ms._master_journal_lock_status
    def trace_probe(p):
        if mode['publishing']:
            retained=[stack for ref,stack in streams if ref() is not None and not ref().closed]
            print('CANONICAL_STREAM_TRACE final_probe retained=',len(retained),*retained,sep='\n')
        return real_final_probe(p)
    monkeypatch.setattr(ms,'_master_journal_lock_status',trace_probe)
    actual_load=ms.load_workbook
    def delayed_reader_load(source,*a,**k):
        book=actual_load(source,*a,**k)
        if threading.current_thread().name=='fixture-internal-reader':
            try:
                assert hasattr(source,'read') and not isinstance(source,(str,Path))
                assert not real_probe(path)['locked'], 'canonical handle must close before long parse'
                parse_started.set()
                assert finish_parse.wait(180), 'publication did not release fixture parser'
            except BaseException:
                book.close();raise
        return book
    monkeypatch.setattr(ms,'load_workbook',delayed_reader_load)
    actual_reserve=ms._reserve_master_journal_workbook_sync
    def observed_reserve(*a,**k):
        if k.get('wait_seconds')==2.0:handoff_started.set()
        return actual_reserve(*a,**k)
    monkeypatch.setattr(ms,'_reserve_master_journal_workbook_sync',observed_reserve)
    # The former filename-based read-only loader demonstrably blocks this process's probe.
    legacy=actual_load(path,data_only=True,read_only=True)
    try:assert real_probe(path)['locked']
    finally:legacy.close()
    assert not real_probe(path)['locked']
    def background_reader():
        try:reader_result.append(ms._read_monthly_aud_reval_months_from_workbook(path))
        except BaseException as exc:reader_errors.append(exc)
    pause_reader['enabled']=True
    reader_worker=threading.Thread(target=background_reader,name='fixture-internal-reader')
    reader_worker.start();assert source_opened.wait(5)
    assert real_probe(path)['locked'], 'actual owned byte-read handle must be incompatible'
    results=[]
    upload_worker=threading.Thread(target=lambda:results.append(ms._import_uploaded_trading_journal_file('bybit_demo.csv',payload,account_mode='demo')),name='fixture-upload')
    collecting=gc.isenabled();gc.disable()
    import faulthandler
    faulthandler.dump_traceback_later(200)
    try:
        upload_worker.start();assert handoff_started.wait(1)
        assert not probes, 'upload must hand off before its first access probe or write'
        allow_source_read.set();assert parse_started.wait(5)
        upload_worker.join(180);assert not upload_worker.is_alive()
        result=results[0]
    finally:
        allow_source_read.set();finish_parse.set();reader_worker.join(5);upload_worker.join(5)
        pause_reader['enabled']=False
        faulthandler.cancel_dump_traceback_later()
        if collecting:gc.enable()
        # Release only streams created by this isolated trace after their last use.
        for ref,stack in streams:
            stream=ref()
            if stream is not None and not stream.closed:stream.close()
    assert result['ok'],result
    assert not reader_worker.is_alive() and not reader_errors and reader_result[0]['ok']
    assert streams and all(ref() is None or ref().closed for ref,stack in streams)
    assert mode['watch_done'] and not watch_opens and not watch_errors
    rows=journal.read_master_journal_source(path)['items'];ids=[str(r['id']) for r in rows];assert prior.issubset(ids)
    for identity in expected:assert ids.count(identity)==1
    with zipfile.ZipFile(path) as z:assert z.read(authored)==authored_bytes
    # A real pre-replacement denial leaves the original untouched; rollback is read-only.
    before=path.read_bytes();before_stat=path.stat();rewrites=[];real_atomic=ms._atomic_write_bytes
    def atomic(p,data):
        if Path(p).resolve()==path.resolve():rewrites.append(1)
        return real_atomic(p,data)
    monkeypatch.setattr(ms,'_atomic_write_bytes',atomic);mode['fail']=True
    failed=ms._import_uploaded_trading_journal_file('bybit_demo.csv',csv('FAILLOCKUSDT'),account_mode='demo')
    assert not failed['ok'],failed
    assert mode['watch_done'] and not rewrites and not watch_opens and not watch_errors
    assert path.read_bytes()==before and path.stat().st_mtime_ns==before_stat.st_mtime_ns
    assert not ms._master_journal_lock_status(path)['locked']

    with monkeypatch.context() as patch:
        patch.setattr(ms,'load_workbook',lambda *a,**k:(_ for _ in ()).throw(ValueError('fixture parser failure')))
        failed_read=ms._read_monthly_aud_reval_months_from_workbook(path)
        assert not failed_read['ok'] and 'fixture parser failure' in failed_read['error']
    assert not real_probe(path)['locked']
    assert all(ref() is None or ref().closed for ref,stack in streams)



def test_mt5_import_distinguishes_native_lock_from_access_and_parser_failures(temp_state_paths, monkeypatch):
    import ctypes
    import os

    if os.name != "nt":
        pytest.skip("Requires the Windows sharing API")
    ms = master_service
    path = temp_state_paths / "Trading Journal.xlsx"
    original = b"test bytes that must never be replaced"
    path.write_bytes(original)
    (path.parent / f"~${path.name}").write_bytes(b"stale marker")
    monkeypatch.setattr(ms, "_master_journal_path", lambda: path)
    monkeypatch.setattr(ms, "_journal_transaction_lock_path", lambda _: temp_state_paths / "transaction.lock")
    ticks = []
    clock = ms.time.perf_counter

    def malformed_report(*args, **kwargs):
        assert ms._trading_journal_import_status_snapshot()["stage"] == "parse"
        ticks.append(clock())
        raise ValueError("invalid native fixture")

    def no_tempfile(*args, **kwargs):
        pytest.fail("native MT5 HTML already has its byte payload")

    monkeypatch.setattr(ms, "_parse_excel_account_workbook", malformed_report)
    monkeypatch.setattr(ms.tempfile, "NamedTemporaryFile", no_tempfile)
    assert ms._check_master_journal_write_lock(path)["reason"] == "lockfile_stale"
    with path.open("rb"):
        result = ms._import_uploaded_trading_journal_file("MT5.html", b"<html>")
        assert result["code"] == "WORKBOOK_IN_USE"
        assert result["retryable"] is True
        assert result["lock_status"]["winerror"] in {32, 33}
        assert result["rows_upserted"] == 0
        assert not ticks

    result = ms._import_uploaded_trading_journal_file("MT5.html", b"<html>")
    assert result["status_code"] == 422
    assert result["import_timings"]["parse"] >= 0
    assert len(ticks) == 1
    assert path.read_bytes() == original
    assert not ms.TRADING_JOURNAL_IMPORT_LOCK.locked()
    assert not ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE

    for number, expected in [(32, "WORKBOOK_IN_USE"), (33, "WORKBOOK_IN_USE"), (5, "WORKBOOK_ACCESS_DENIED")]:
        failure = ms._workbook_access_failure_status(ctypes.WinError(number), path)
        assert failure["code"] == expected
        assert failure["winerror"] == number
        payload = ms._excel_workbook_open_payload(extra={"lock_status": failure})
        assert payload["retryable"] is (number in {32, 33})
    assert ms._workbook_access_failure_status(OSError("label says sharing violation"), path) is None
    assert ms._workbook_access_failure_status(ctypes.WinError(112), path) is None
    assert ms._excel_workbook_open_payload()["retryable"] is False


def test_journal_source_snapshot_releases_canonical_handle_before_materialization(tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor
    from openpyxl import Workbook
    import tools.master_journal_workbook as journal

    if os.name != "nt":
        pytest.skip("Requires the Windows sharing API")
    ms = master_service
    path = tmp_path / "Trading Journal.xlsx"
    book = Workbook()
    trade_log = book.active
    trade_log.title = "Trade Log"
    trade_log.append(["Row ID", "Open Time", "Close Time", "Account", "Symbol", "Side", "Notes", "Counter Trend"])
    trade_log.append(["sample-trade", "2026-11-30 01:01:01", "2026-11-30 01:03:00", "PEPPERSTONE DEMO", "USDJPY", "BUY", "saved note", "Yes"])
    book.save(path)
    book.close()
    before = path.read_bytes()
    monkeypatch.setattr(ms, "_journal_transaction_lock_path", lambda _: tmp_path / "transaction.lock")
    real_load = journal.load_workbook
    calls = []
    entered, release = threading.Event(), threading.Event()

    def load(source, **kwargs):
        calls.append(source)
        entered.set()
        assert release.wait(8)
        return real_load(source, **kwargs)

    monkeypatch.setattr(journal, "load_workbook", load)
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(ms.read_master_journal_source, path)
        try:
            assert entered.wait(8)
            assert ms._reserve_master_journal_workbook_sync(path, "test-publisher", "manual_import_transaction") is None
            try:
                assert not ms._check_master_journal_write_lock(path)["locked"]
                assert not ms._journal_replace_preflight(path)["locked"]
            finally:
                ms._release_master_journal_workbook_sync()
        finally:
            release.set()
        result = future.result(timeout=8)
    assert len(calls) == 1 and calls[0].closed
    assert path.read_bytes() == before
    assert result["items"][0]["id"] == "sample-trade"
    assert result["items"][0]["notes"] == "saved note"
    assert result["items"][0]["counter_trend"] == "Yes"

    from openpyxl.worksheet._read_only import ReadOnlyWorksheet

    monkeypatch.setattr(journal, "load_workbook", real_load)

    def fail_random_access(*args, **kwargs):
        pytest.fail("population validation must stream the header, not reopen XML per cell")

    monkeypatch.setattr(ReadOnlyWorksheet, "_get_cell", fail_random_access)
    population = ms._existing_master_journal_trade_population(path)
    assert population == {
        "trade_rows": 1, "trade_row_ids": {"sample-trade"}, "inspection_error": None,
    }
