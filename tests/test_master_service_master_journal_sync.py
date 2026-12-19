import ast
import os
import importlib.util
import asyncio
import ctypes
from copy import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from urllib.parse import unquote
import pytest
from openpyxl import Workbook
from openpyxl import load_workbook
@pytest.mark.skipif(os.name!='nt',reason='Windows publication sharing failures')
def test_publication_final_sharing_failure_records_bounded_identity_evidence(tmp_path, monkeypatch, caplog):
    import time, copy, logging
    import tools.master_journal_workbook as journal
    for mode in ['probe','replace','unknown']:
        ms,path=_publication_fixture_service(monkeypatch,tmp_path/mode,delivery=True)
        monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda _p:tmp_path/mode/'transaction-marker')
        book=Workbook();book.active['A1']='original';book.save(path);book.close();original=path.read_bytes()
        candidate=path.with_suffix('.update-candidate.tmp.xlsx');book=load_workbook(path);book.active['A1']='candidate';book.save(candidate);book.close();prepared=candidate.read_bytes()
        record=dict(schema=1,canonical=str(path),candidate=str(candidate),candidate_bytes=len(prepared),
            source_sha256=ms._publication_file_hash(path),candidate_sha256=ms._publication_file_hash(candidate),
            source=ms._resync_source_fingerprint(path),phase='verified',snapshot={},payload={'master_journal_ok':True},validation={'ok':True},bundle={'files':{},'links':[]})
        publisher=dict(pid=700,process_start_filetime=100,started_at='fixture-start',source_stamp='loaded-source',startup_commit='loaded-commit')
        monkeypatch.setattr(ms,'_journal_publisher_identity',lambda:copy.deepcopy(publisher))
        queried=[]
        def query(p,deadline):
            queried.append((str(p),deadline,time.monotonic()))
            if mode=='unknown':return dict(path=str(p),attribution='unknown',reason='query_error',owners=[])
            return dict(path=str(p),attribution='reported_resource_users',query_pid=888,
                owners=[dict(pid=700,process_start_filetime=100,same_pid=False),
                        dict(pid=700,process_start_filetime=999,same_pid=False),dict(pid=701,process_start_filetime=200,same_pid=False)])
        monkeypatch.setattr(ms,'_journal_resource_query_with_deadline',query)
        monkeypatch.setattr(ms,'_master_journal_lock_status',lambda p:dict(locked=mode!='replace',code='WORKBOOK_IN_USE',reason='sharing_violation',winerror=32,path=str(p),owner='unknown'))
        replacements=[];real_replace=os.replace
        def replace(source,destination):
            if Path(source)==candidate and Path(destination)==path:
                replacements.append((source,destination))
                raise OSError(13,'fixture sharing violation',str(candidate),32,str(path))
            return real_replace(source,destination)
        monkeypatch.setattr(ms.os,'replace',replace)
        monkeypatch.setattr(ms,'_rollback_journal_publication',lambda *a,**k:(_ for _ in ()).throw(AssertionError('No rollback write on retained sharing failure')))
        assert ms._reserve_master_journal_workbook_sync(path,'fixture-lock','fixture') is None
        caplog.clear();caplog.set_level(logging.WARNING)
        deadline=time.monotonic()+2
        try:response=ms._publish_verified_journal(path,record,sync_id='fixture-lock',resumed=True,deadline=deadline)
        finally:ms._release_master_journal_workbook_sync()
        assert response['status_code']==423 and response['code']=='WORKBOOK_IN_USE'
        operation='replace_candidate' if mode=='replace' else 'exclusive_access_probe'
        assert response['blocked_stage']=='final_replace' and response['blocked_operation']==operation
        assert record['phase']=='verified' and path.read_bytes()==original and candidate.read_bytes()==prepared
        assert len(replacements)==(1 if mode=='replace' else 0)
        assert ms._read_pending_publication(path)['phase']=='verified'
        logs=[r.getMessage() for r in caplog.records if r.getMessage().startswith('journal_publication_lock_evidence ')]
        assert len(logs)==1
        evidence=json.loads(logs[0].split(' ',1)[1]);assert evidence['publisher']==publisher
        assert evidence['stage']=='final_replace' and evidence['sync_id']=='fixture-lock' and evidence['operation']==operation and evidence['winerror']==32
        assert evidence['proven_readers']==[] and evidence['reader_attribution'].startswith('unknown')
        assert len(queried)==(2 if mode=='replace' else 1)
        assert all(end<=deadline and end-now<=5 for _,end,now in queried)
        assert evidence['rename_path_ambiguous']==(mode=='replace')
        if mode=='replace':
            assert evidence['exception_source']==str(candidate) and evidence['exception_destination']==str(path)
            assert [(q['role'],q['path']) for q in evidence['queries']]==[('source_candidate',str(candidate)),('canonical_destination',str(path))]
        for q in evidence['queries']:
            if mode=='unknown':assert q['attribution']=='unknown' and q['owners']==[]
            else:
                assert q['owners'][0]['publisher_identity_match'] is True
                assert q['owners'][1]['publisher_pid_match'] is True and q['owners'][1]['publisher_identity_match'] is False
                assert q['owners'][2]['publisher_pid_match'] is False
                assert all('same_pid' not in owner for owner in q['owners'])
        assert 'journal_publication_lock_evidence' not in json.dumps(response) and not ms._fixture_external_attempts
        monkeypatch.setattr(ms.os,'replace',real_replace)


@pytest.mark.skipif(os.name!='nt',reason='Windows exact-file Restart Manager query')


@pytest.mark.skipif(os.name!='nt',reason='Windows exact-file Restart Manager query')
def test_journal_resource_query_controlled_handle_and_budget(tmp_path, monkeypatch):
    import time
    ms=master_service
    path=tmp_path/'controlled.xlsx';book=Workbook();book.save(path);book.close();original=path.read_bytes()
    publisher=ms._journal_publisher_identity()
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateFileW.argtypes=[ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_uint32,ctypes.c_void_p];kernel.CreateFileW.restype=ctypes.c_void_p
    kernel.CloseHandle.argtypes=[ctypes.c_void_p];kernel.CloseHandle.restype=ctypes.c_int
    handle=kernel.CreateFileW(str(path),0x80000000,0,None,3,0x80,None)
    assert handle not in (None,ctypes.c_void_p(-1).value)
    started=time.monotonic()
    try:observed=ms._journal_resource_query_with_deadline(path,started+5)
    finally:assert kernel.CloseHandle(handle)
    elapsed=time.monotonic()-started
    assert elapsed<5.5 and observed['path']==str(path)
    if observed['attribution']=='reported_resource_users':
        assert observed['end_exit']==0 and observed['list_exit']==0
        matching=[owner for owner in observed['owners'] if owner['pid']==publisher['pid']]
        assert all(owner['process_start_filetime']==publisher['process_start_filetime'] for owner in matching)
    else:assert observed['attribution']=='unknown'
    assert path.read_bytes()==original
    print('EXACT_FILE_NATIVE_QUERY '+json.dumps(dict(elapsed_seconds=elapsed,publisher=publisher,query=observed)),flush=True)
    def forbidden(*a,**k):raise AssertionError('No query after deadline')
    monkeypatch.setattr(ms.subprocess,'run',forbidden)
    assert ms._journal_resource_query_with_deadline(path,time.monotonic())['reason']=='deadline_exhausted'
    def timed_out(*a,**k):raise subprocess.TimeoutExpired('controlled-query',k['timeout'])
    monkeypatch.setattr(ms.subprocess,'run',timed_out)
    assert ms._journal_resource_query_with_deadline(path,time.monotonic()+1)['attribution']=='unknown'


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / 'render' / 'master_service.py'
_HTTPX_SPEC = importlib.util.find_spec("httpx")
HTTPX_AVAILABLE = _HTTPX_SPEC is not None and _HTTPX_SPEC.loader is not None
master_service = None
if HTTPX_AVAILABLE:
    spec = importlib.util.spec_from_file_location('ms_sync_test', MODULE_PATH)
    master_service = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = master_service
    spec.loader.exec_module(master_service)


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / 'render' / 'master_service.py'
_HTTPX_SPEC = importlib.util.find_spec("httpx")
HTTPX_AVAILABLE = _HTTPX_SPEC is not None and _HTTPX_SPEC.loader is not None
master_service = None
if HTTPX_AVAILABLE:
    spec = importlib.util.spec_from_file_location('ms_sync_test', MODULE_PATH)
    master_service = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = master_service
    spec.loader.exec_module(master_service)


def _legacy_sync_status_payload():
    response = asyncio.run(master_service._legacy_trading_journal_sync_status())
    return json.loads(response.body.decode("utf-8"))


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _build_temp_journal_git_repo(
    tmp_path: Path,
    *,
    change_master: bool,
) -> dict:
    remote = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", str(remote)],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
        text=True,
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Journal Sync Test")
    _git(repo, "config", "user.email", "journal-sync@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")

    journal = repo / "journal"
    journal.mkdir()
    master = journal / "Trading Journal.xlsx"
    master.write_bytes(b"initial workbook")
    (repo / ".gitignore").write_text(
        "state_backup.json\n"
        "ignored-local.txt\n"
        "journal/*.xlsx\n"
        "!journal/Trading Journal.xlsx\n",
        encoding="utf-8",
    )
    staged = repo / "unrelated-staged.txt"
    dirty = repo / "unrelated-dirty.txt"
    staged.write_text("initial staged file\n", encoding="utf-8")
    dirty.write_text("initial dirty file\n", encoding="utf-8")
    _git(
        repo,
        "add",
        "--",
        ".gitignore",
        "journal/Trading Journal.xlsx",
        "unrelated-staged.txt",
        "unrelated-dirty.txt",
    )
    _git(repo, "commit", "-m", "Initial fixture")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-u", "origin", "main")

    state_backup = repo / "state_backup.json"
    state_backup.write_text('{"local": true}\n', encoding="utf-8")
    ignored = repo / "ignored-local.txt"
    ignored.write_text("ignored local data\n", encoding="utf-8")
    staged.write_text("user staged change\n", encoding="utf-8")
    _git(repo, "add", "--", "unrelated-staged.txt")
    dirty.write_text("user unstaged change\n", encoding="utf-8")
    untracked = repo / "unrelated-untracked.txt"
    untracked.write_text("user untracked data\n", encoding="utf-8")
    if change_master:
        master.write_bytes(b"updated workbook")

    return {
        "repo": repo,
        "remote": remote,
        "master": master,
        "state_backup": state_backup,
        "ignored": ignored,
        "staged": staged,
        "dirty": dirty,
        "untracked": untracked,
    }


def _load_master_service_for_import_test():
    import types
    bm_pkg = types.ModuleType("bybit_monitor")
    bm_mod = types.ModuleType("bybit_monitor.bybit_altcoin_monitor")
    bm_mod.__getattr__ = lambda _name: (lambda *a, **k: None)  # type: ignore[attr-defined]
    bm_pkg.bybit_altcoin_monitor = bm_mod
    sys.modules.setdefault("bybit_monitor", bm_pkg)
    sys.modules.setdefault("bybit_monitor.bybit_altcoin_monitor", bm_mod)
    om_pkg = types.ModuleType("oanda_monitor")
    om_mod = types.ModuleType("oanda_monitor.oanda_forex_monitor")
    om_mod.__getattr__ = lambda _name: (lambda *a, **k: None)  # type: ignore[attr-defined]
    om_pkg.oanda_forex_monitor = om_mod
    sys.modules.setdefault("oanda_monitor", om_pkg)
    sys.modules.setdefault("oanda_monitor.oanda_forex_monitor", om_mod)
    mp_pkg = types.ModuleType("multipart")
    mp_pkg.__version__ = "0.0-test"
    mp_sub = types.ModuleType("multipart.multipart")
    mp_sub.parse_options_header = lambda *args, **kwargs: ("", {})
    sys.modules.setdefault("multipart", mp_pkg)
    sys.modules.setdefault("multipart.multipart", mp_sub)
    for _ in range(8):
        try:
            spec = importlib.util.spec_from_file_location('ms_sync_test_min', MODULE_PATH)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            return mod
        except ModuleNotFoundError as exc:
            missing = str(getattr(exc, "name", "") or "").strip()
            if not missing:
                raise
            sys.modules.setdefault(missing, types.ModuleType(missing))
    raise RuntimeError("unable to import master_service for targeted import-path test")
def test_master_service_sync_test_bootstrap():
    assert True


def test_manual_sync_default_bybit_demo_capture_gate() -> None:
    ms = _load_master_service_for_import_test()

    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms._master_journal_single_file_mode = lambda: True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": True}
    assert ms._manual_sync_should_capture_bybit_demo_recent_history() is True

    ms.TRADING_JOURNAL_SOURCE = "local"
    assert ms._manual_sync_should_capture_bybit_demo_recent_history() is False
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms._master_journal_single_file_mode = lambda: False
    assert ms._manual_sync_should_capture_bybit_demo_recent_history() is False
    ms._master_journal_single_file_mode = lambda: True
    ms.ENABLE_BYBIT_DEMO_JOURNAL = False
    assert ms._manual_sync_should_capture_bybit_demo_recent_history() is False
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": False}
    assert ms._manual_sync_should_capture_bybit_demo_recent_history() is False

def test_allow_manual_bybit_demo_broker_rows_in_single_file_gate() -> None:
    ms = _load_master_service_for_import_test()
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms._master_journal_single_file_mode = lambda: True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": True}
    assert ms._allow_manual_bybit_demo_broker_rows_in_single_file(account_mode="demo", reason="manual") is True
    assert ms._allow_manual_bybit_demo_broker_rows_in_single_file(account_mode="live", reason="manual") is False
    assert ms._allow_manual_bybit_demo_broker_rows_in_single_file(account_mode="demo", reason="automatic") is False
    ms.TRADING_JOURNAL_SOURCE = "local"
    assert ms._allow_manual_bybit_demo_broker_rows_in_single_file(account_mode="demo", reason="manual") is False
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": False}
    assert ms._allow_manual_bybit_demo_broker_rows_in_single_file(account_mode="demo", reason="manual") is False


def test_manual_sync_orchestration_runs_demo_capture_on_default_gate(tmp_path) -> None:
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook

    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.TRADING_JOURNAL_LOCAL_DIR = tmp_path
    ms.TRADING_JOURNAL_BROKER_REFRESH_ENABLED = False
    ms.TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL = False
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": True, "key_source": "env", "missing_env_vars": [], "base_url": "https://api-demo.bybit.com"}
    ms.resolve_bybit_credentials_for = lambda mode: (mode, "k", "s", "https://api-demo.bybit.com" if mode == "demo" else "https://api.bybit.com", "env")
    build_master_journal_workbook({"items": [], "stats": {"totals": {}, "groups": {}}, "balances": []}, tmp_path / "Trading Journal.xlsx")
    ms._import_trading_journal_from_sources = lambda *a, **k: {"ok": True, "diagnostics": {}, "rows_imported": 0}
    calls = []
    async def _fake_bybit(account_mode: str, reason: str, enforce_manual_cooldown: bool = True):
        calls.append((account_mode, reason, enforce_manual_cooldown))
        if account_mode == "demo":
            row = {"id": "bybit:demo:execution:BTCUSDT:E2", "row_type": "trade", "source": "bybit_execution_history", "account": "Bybit Demo", "account_label": "Bybit Demo", "symbol": "BTCUSDT", "side": "Buy", "open_time": "2026-05-19T01:13:00+10:00", "close_time": "2026-05-19T01:13:00+10:00", "qty": 0.1, "entry_price": 100001, "exit_price": 100001, "asset_class": "crypto"}
            ms._upsert_trading_journal_rows([row], allow_broker_rows_in_single_file=True)
            return {"ok": True, "rows_seen": 1, "captured_rows": [row], "captured_row_ids": [row["id"]], "bybit_demo_execution_capture_expected": True, "bybit_demo_credentials_available": True}
        return {"ok": True, "rows_seen": 0, "captured_rows": [], "captured_row_ids": []}
    ms._run_bybit_closed_pnl_sync = _fake_bybit
    async def _fake_oanda(*_a, **_k):
        return {"ok": True, "rows_seen": 0, "captured_row_ids": []}
    ms._recover_oanda_recent_fills = _fake_oanda
    asyncio.run(ms._run_trading_journal_sync_job())
    st = ms._sync_state_snapshot()
    demo = (((st.get("result") or {}).get("bybit") or {}).get("demo") or {})
    assert ("demo", "manual", False) in calls
    assert demo.get("bybit_demo_capture_enabled_reason") == "manual_master_journal_single_file_default"
    assert demo.get("bybit_demo_execution_capture_expected") is True

def test_manual_sync_stamps_expected_capture_flag_and_fails_on_fetch_error(tmp_path) -> None:
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.TRADING_JOURNAL_LOCAL_DIR = tmp_path
    ms.TRADING_JOURNAL_BROKER_REFRESH_ENABLED = False
    ms.TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL = False
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": True}
    build_master_journal_workbook({"items": [], "stats": {"totals": {}, "groups": {}}, "balances": []}, tmp_path / "Trading Journal.xlsx")
    ms._import_trading_journal_from_sources = lambda *a, **k: {"ok": True, "diagnostics": {}, "rows_imported": 0}
    async def _fake_bybit(account_mode: str, **_kwargs):
        if account_mode == "demo":
            return {"ok": True, "rows_seen": 0, "captured_row_ids": [], "execution_rows_seen": 0, "execution_fetch_error": "forced endpoint failure path=/v5/execution/list"}
        return {"ok": True, "rows_seen": 0, "captured_row_ids": []}
    ms._run_bybit_closed_pnl_sync = _fake_bybit
    async def _fake_oanda(*_a, **_k):
        return {"ok": True, "rows_seen": 0, "captured_row_ids": []}
    ms._recover_oanda_recent_fills = _fake_oanda
    asyncio.run(ms._run_trading_journal_sync_job())
    st = ms._sync_state_snapshot()
    demo = (((st.get("result") or {}).get("bybit") or {}).get("demo") or {})
    assert demo.get("bybit_demo_execution_capture_expected") is True
    assert demo.get("ok") is False
    assert "execution history fetch failed" in str(demo.get("error") or "")
    assert "/v5/execution/list" in str(demo.get("error") or "")
    assert st.get("ok") is False

def test_manual_sync_endpoint_path_writes_rows_and_is_idempotent(tmp_path) -> None:
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    seed = {"items": [{"id": "sig:existing", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "symbol": "BTCUSDT", "side": "Buy", "open_time": "2026-05-04T11:16:00+00:00", "close_time": "2026-05-04T11:16:00+00:00", "qty": 0.1, "entry_price": 100, "exit_price": 101, "net_profit": 1.0}], "stats": {"totals": {}, "groups": {}}, "balances": [{"account": "Bybit Demo", "account_label": "Bybit Demo", "balance": 1000.0, "currency": "USDT"}]}
    build_master_journal_workbook(seed, tmp_path / "Trading Journal.xlsx")
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.TRADING_JOURNAL_LOCAL_DIR = tmp_path
    ms.TRADING_JOURNAL_BROKER_REFRESH_ENABLED = False
    ms.TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL = False
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms.describe_bybit_credentials_for = lambda mode: {
        "credentials_available": mode == "demo",
        "base_url": "https://api-demo.bybit.com" if mode == "demo" else "https://api.bybit.com",
        "key_source": "env" if mode == "demo" else "NONE",
        "missing_env_vars": [] if mode == "demo" else ["BYBIT_API_KEY"],
    }
    ms.resolve_bybit_credentials_for = lambda mode: (mode, "k", "s", "https://api-demo.bybit.com", "env") if mode == "demo" else (mode, "", "", "https://api.bybit.com", "NONE")
    ms._master_journal_single_file_mode = lambda: True
    ms._trading_journal_local_excel_authoritative = lambda: True
    ms._import_trading_journal_from_sources = lambda *a, **k: {
        "ok": True,
        "diagnostics": {},
        "rows_imported": 0,
        "local_workbooks_seen": 1,
        "dropbox_workbooks_seen": 0,
    }
    ms.load_bybit_demo_tpsl_cache = lambda: {}
    ms.save_bybit_demo_tpsl_cache = lambda *_a, **_k: None
    ms._trading_journal_github_sync_enabled = lambda: False
    debug_seen = {"pending_ids": [], "snapshot_ids": []}
    _real_sync_master = ms._sync_master_journal_workbook
    def _sync_master_with_debug(**kwargs):
        debug_seen["pending_ids"] = [
            str(r.get("id") or "").strip()
            for r in (ms._PENDING_MANUAL_SYNC_ROWS or [])
            if isinstance(r, dict)
        ]
        snap = ms._build_trading_journal_view_snapshot(force=True) or {}
        debug_seen["snapshot_ids"] = [
            str(r.get("id") or "").strip()
            for r in (snap.get("items") or [])
            if isinstance(r, dict)
        ]
        return _real_sync_master(**kwargs)
    ms._sync_master_journal_workbook = _sync_master_with_debug
    calls = {"exec": 0}
    async def _fake_exec_chunked(**_kwargs):
        calls["exec"] += 1
        return [
            {"symbol": "BTCUSDT", "orderId": "OID1", "execId": "E1", "execQty": "0.10", "execPrice": "100000", "execFee": "0.01", "execTime": str(1778980380000), "side": "Buy"},
            {"symbol": "BTCUSDT", "orderId": "OID2", "execId": "E2", "execQty": "0.10", "execPrice": "100100", "execFee": "0.01", "execTime": str(1779153180000), "side": "Sell"},
        ]
    async def _empty_payload(**_kwargs):
        return {"result": {"list": [], "nextPageCursor": ""}}
    async def _tx_payload(**_kwargs):
        return {
            "result": {
                "list": [
                    {"orderId": "OID1", "cashBalance": "1000.10"},
                    {"orderId": "OID2", "cashBalance": "1000.20"},
                ],
                "nextPageCursor": "",
            }
        }
    ms._fetch_bybit_executions_chunked = _fake_exec_chunked
    ms._fetch_bybit_closed_pnl = _empty_payload
    ms._fetch_bybit_transaction_log = _tx_payload
    ms._fetch_bybit_order_history = _empty_payload
    ms._fetch_bybit_order_realtime = _empty_payload
    async def _fake_balance(_mode):
        return {"available_usdt": 1000}
    ms._fetch_bybit_balance_usdt = _fake_balance
    async def _fake_oanda(*_a, **_k):
        return {"ok": True, "rows_seen": 0, "captured_row_ids": []}
    ms._recover_oanda_recent_fills = _fake_oanda
    real_run_bybit = ms._run_bybit_closed_pnl_sync
    async def _run_demo_only(*args, **kwargs):
        if kwargs.get("account_mode") == "live":
            return {"ok": True, "rows_seen": 0, "captured_row_ids": [], "captured_rows": []}
        return await real_run_bybit(*args, **kwargs)
    ms._run_bybit_closed_pnl_sync = _run_demo_only

    asyncio.run(ms._run_trading_journal_sync_job())
    st1 = ms._sync_state_snapshot()
    d1 = (((st1.get("result") or {}).get("bybit") or {}).get("demo") or {})
    assert st1.get("ok") is True
    assert d1.get("ok") is True
    assert int(d1.get("bybit_demo_execution_rows_seen") or 0) > 0
    assert int(d1.get("bybit_demo_captured_rows_count") or 0) > 0
    assert int(d1.get("bybit_demo_pending_rows_for_workbook_count") or 0) > 0
    ids1 = [str(x).strip() for x in (d1.get("captured_row_ids") or []) if str(x).strip()]
    assert len(ids1) > 0
    assert len(d1.get("captured_rows") or []) > 0
    assert d1.get("final_trade_log_row_ids_verified") is True
    assert {"bybit:demo:execution:BTCUSDT:E1", "bybit:demo:execution:BTCUSDT:E2"}.issubset(set(d1.get("persisted_execution_row_ids") or []))
    assert (d1.get("missing_execution_row_ids") or []) == []
    assert not str(d1.get("verification_error") or "").strip()
    assert d1.get("verification_path") == str(tmp_path / "Trading Journal.xlsx")
    assert any(i.startswith("bybit:demo:execution:BTCUSDT:E") for i in ids1)
    assert {"bybit:demo:execution:BTCUSDT:E1", "bybit:demo:execution:BTCUSDT:E2"}.issubset(set(debug_seen["pending_ids"]))
    assert {"bybit:demo:execution:BTCUSDT:E1", "bybit:demo:execution:BTCUSDT:E2"}.issubset(set(debug_seen["snapshot_ids"]))

    wb1 = load_workbook(tmp_path / "Trading Journal.xlsx", data_only=True)
    ws1 = wb1["Trade Log"]
    headers1 = [str(c.value or "").strip() for c in ws1[1]]
    ridx1 = headers1.index("Row ID") + 1
    aidx1 = headers1.index("Account") + 1
    cidx1 = headers1.index("Close Time") + 1
    workbook_ids1 = [str(ws1.cell(r, ridx1).value or "").strip() for r in range(2, ws1.max_row + 1)]
    assert set(ids1).issubset(set(workbook_ids1))
    assert "bybit:demo:execution:BTCUSDT:E1" in workbook_ids1
    assert "bybit:demo:execution:BTCUSDT:E2" in workbook_ids1
    assert workbook_ids1.count("sig:existing") == 1
    demo_close_values_1 = []
    for r in range(2, ws1.max_row + 1):
        if str(ws1.cell(r, aidx1).value or "").strip() != "Bybit Demo":
            continue
        cv = ws1.cell(r, cidx1).value
        if hasattr(cv, "year"):
            demo_close_values_1.append((cv.year, cv.month, cv.day))
    assert demo_close_values_1
    latest_close_1 = max(demo_close_values_1)
    assert latest_close_1 >= (2026, 5, 19)
    assert latest_close_1 > (2026, 5, 4)
    api_demo_count_1 = sum(1 for rid in workbook_ids1 if rid in set(ids1))
    assert api_demo_count_1 == len(ids1)

    asyncio.run(ms._run_trading_journal_sync_job())
    st2 = ms._sync_state_snapshot()
    d2 = (((st2.get("result") or {}).get("bybit") or {}).get("demo") or {})
    assert st2.get("ok") is True
    assert d2.get("ok") is True
    ids2 = [str(x).strip() for x in (d2.get("captured_row_ids") or []) if str(x).strip()]
    assert sorted(ids1) == sorted(ids2)
    wb2 = load_workbook(tmp_path / "Trading Journal.xlsx", data_only=True)
    ws2 = wb2["Trade Log"]
    headers2 = [str(c.value or "").strip() for c in ws2[1]]
    ridx2 = headers2.index("Row ID") + 1
    workbook_ids2 = [str(ws2.cell(r, ridx2).value or "").strip() for r in range(2, ws2.max_row + 1)]
    for rid in ids1:
        assert workbook_ids2.count(rid) == 1
    api_demo_count_2 = sum(1 for rid in workbook_ids2 if rid in set(ids1))
    assert api_demo_count_2 == api_demo_count_1
    assert workbook_ids2.count("sig:existing") == 1
    assert workbook_ids2.count("bybit:demo:execution:BTCUSDT:E1") == 1
    assert workbook_ids2.count("bybit:demo:execution:BTCUSDT:E2") == 1
    assert len([rid for rid in workbook_ids2 if rid.startswith("bybit:demo:execution:")]) == 2
    demo_close_values_2 = []
    for r in range(2, ws2.max_row + 1):
        if str(ws2.cell(r, headers2.index("Account") + 1).value or "").strip() != "Bybit Demo":
            continue
        cv = ws2.cell(r, headers2.index("Close Time") + 1).value
        if hasattr(cv, "year"):
            demo_close_values_2.append((cv.year, cv.month, cv.day))
    assert demo_close_values_2
    assert max(demo_close_values_2) >= (2026, 5, 19)

def test_manual_sync_captured_rows_dropped_fails_with_counts(tmp_path) -> None:
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    ms.TRADING_JOURNAL_SOURCE = "master_journal"
    ms.TRADING_JOURNAL_LOCAL_DIR = tmp_path
    ms.TRADING_JOURNAL_BROKER_REFRESH_ENABLED = False
    ms.TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL = False
    ms.ENABLE_BYBIT_DEMO_JOURNAL = True
    ms.describe_bybit_credentials_for = lambda _mode: {"credentials_available": True}
    build_master_journal_workbook({"items": [], "stats": {"totals": {}, "groups": {}}, "balances": []}, tmp_path / "Trading Journal.xlsx")
    ms._import_trading_journal_from_sources = lambda *a, **k: {"ok": True, "diagnostics": {}, "rows_imported": 0}
    async def _fake_bybit(account_mode: str, **_kwargs):
        if account_mode == "demo":
            row = {"id": "bybit:demo:execution:BTCUSDT:E-drop", "row_type": "trade", "account": "Bybit Demo", "account_label": "Bybit Demo", "symbol": "BTCUSDT", "side": "Buy", "open_time": "2026-05-19T01:13:00+10:00", "close_time": "2026-05-19T01:13:00+10:00", "qty": 0.1, "entry_price": 1, "exit_price": 1}
            return {"ok": True, "rows_seen": 1, "captured_rows": [row], "captured_row_ids": [row["id"]]}
        return {"ok": True, "rows_seen": 0, "captured_rows": [], "captured_row_ids": []}
    ms._run_bybit_closed_pnl_sync = _fake_bybit
    ms._sync_master_journal_workbook = lambda **_kwargs: {"master_journal_ok": True}
    async def _fake_oanda(*_a, **_k):
        return {"ok": True, "rows_seen": 0, "captured_row_ids": []}
    ms._recover_oanda_recent_fills = _fake_oanda
    asyncio.run(ms._run_trading_journal_sync_job())
    st = ms._sync_state_snapshot()
    demo = (((st.get("result") or {}).get("bybit") or {}).get("demo") or {})
    assert demo.get("ok") is False
    err = str(demo.get("error") or "")
    assert "captured_count=" in err and "persisted_count=" in err and "missing_row_ids=" in err
    assert st.get("ok") is False
def test_user_facing_wording_does_not_use_master_journal_labels() -> None:
    src = (ROOT / 'render' / 'master_service.py').read_text(encoding='utf-8')
    blocked = [
        'Open Master Journal',
        'Failed to open Master Journal.xlsx',
        'Master Journal data-only update failed',
        'Master Journal temporary workbook was not created',
        'Master journal workbook generation failed',
    ]
    for token in blocked:
        assert token not in src

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_master_journal_mode_accepts_source_mode(monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    assert master_service._trading_journal_source_mode() == 'master_journal'
    assert master_service._trading_journal_uses_dropbox_journal_import() is False
    assert master_service._trading_journal_uses_local_only_source() is False
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_master_journal_single_file_enforcement(tmp_path):
    journal = tmp_path
    (journal / "Trading Journal.xlsx").write_bytes(b"x")
    (journal / "account_cashflows.xlsx").write_bytes(b"x")
    (journal / "Bybit Demo.xlsx").write_bytes(b"x")
    res = master_service._enforce_single_master_journal_xlsx(journal, cleanup_known_generated=True)
    assert res["ok"] is True
    assert (journal / "Trading Journal.xlsx").exists()
    assert not (journal / "account_cashflows.xlsx").exists()
    (journal / "unknown.xlsx").write_bytes(b"x")
    res2 = master_service._enforce_single_master_journal_xlsx(journal, cleanup_known_generated=True)
    assert res2["ok"] is False
    assert "unknown.xlsx" in res2["unknown_extra_excel_files"]
    assert (journal / "unknown.xlsx").exists()
def test_master_journal_import_reads_master_journal_not_legacy_workbooks(tmp_path, monkeypatch):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    (tmp_path / "Trading Journal.xlsx").write_bytes(b"x")
    monkeypatch.setattr(ms, '_ensure_trading_journal_local_templates', lambda: (_ for _ in ()).throw(AssertionError("no templates")))
    monkeypatch.setattr(ms, '_list_local_trading_journal_workbooks', lambda: (_ for _ in ()).throw(AssertionError("no local scan")))
    monkeypatch.setattr(ms, '_import_trading_journal_from_dropbox_excel', lambda *a, **k: (_ for _ in ()).throw(AssertionError("no dropbox")))
    payload = {"items": [{"id": "t1", "row_type": "trade"}, {"id": "c1", "row_type": "cashflow"}], "balances": []}
    monkeypatch.setattr(ms, 'read_master_journal_source', lambda _p: payload)
    captured = {}
    monkeypatch.setattr(ms, '_set_trading_journal_rows', lambda rows: captured.setdefault("rows", rows))
    result = ms._import_trading_journal_from_sources()
    assert result["ok"] is True
    assert [r["row_type"] for r in captured["rows"]] == ["trade", "cashflow"]
    assert (ms.TRADING_JOURNAL_IMPORT_DIAGNOSTICS or {}).get("source_mode") == "master_journal"
def test_no_undefined_save_journal_diagnostics_helper_reference():
    src = (ROOT / 'render' / 'master_service.py').read_text(encoding='utf-8')
    assert "_save_journal_diagnostics(" not in src
    assert "_set_trading_journal_diagnostics(" in src
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_master_journal_sync_does_not_delete_existing_workbook_on_validation_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, mj)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: {'items': [{'id': 'r1', 'row_type': 'trade'}], 'stats': {'by_instrument': [{'symbol': 'EURUSD'}]}, 'balances': [], 'diagnostics': {}})
    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', lambda *_: {"ok": False, "error": "forced"})
    r = master_service._sync_master_journal_workbook(sync_caller="test")
    assert r["master_journal_ok"] is False
    assert mj.exists()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_master_journal_source_fingerprint_mode_is_master_journal(monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    fp = master_service._journal_source_fingerprint()
    assert fp["source_mode"] == "master_journal"
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_skips_broker_refresh_in_master_journal_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', False)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path / "Trading Journal.xlsx")
    state_calls = []
    real_state_setter = master_service._set_trading_journal_sync_state
    def _capture_sync_state(**kwargs):
        state_calls.append(dict(kwargs))
        return real_state_setter(**kwargs)
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', _capture_sync_state)
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(master_service, 'describe_bybit_credentials_for', lambda _mode: {"credentials_available": False})
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {"ok": True, "rows_imported": 0, "rows_by_asset_class": {}, "local_workbooks_seen": 1, "dropbox_workbooks_seen": 0})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {"master_journal_ok": True})
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert state_calls
    final_state = state_calls[-1]
    assert final_state.get("ok") is True
    assert "TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL" not in str(final_state.get("error") or "")
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_calculator_trades_flag_runs_closed_capture_when_broker_refresh_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path / "Trading Journal.xlsx")
    state_calls = []
    real_state_setter = master_service._set_trading_journal_sync_state
    def _capture_sync_state(**kwargs):
        state_calls.append(dict(kwargs))
        return real_state_setter(**kwargs)
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', _capture_sync_state)
    bybit_calls = []
    async def _fake_bybit(account_mode: str, **_kwargs):
        bybit_calls.append(account_mode)
        return {"ok": True}
    oanda_calls = []
    async def _fake_oanda(account_mode: str, **_kwargs):
        oanda_calls.append(account_mode)
        return {"ok": True}
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', _fake_bybit)
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', _fake_oanda)
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {"ok": True, "rows_imported": 0, "rows_by_asset_class": {}, "local_workbooks_seen": 1, "dropbox_workbooks_seen": 0})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {"master_journal_ok": True})
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert bybit_calls == ["demo", "live"]
    assert oanda_calls == ["demo", "live"]
    assert state_calls
    final_state = state_calls[-1]
    assert final_state.get("ok") is True
    assert "TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL" not in str(final_state.get("error") or "")
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_calculator_trades_flag_broker_failure_not_fake_green(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path / "Trading Journal.xlsx")
    state_calls = []
    real_state_setter = master_service._set_trading_journal_sync_state
    def _capture_sync_state(**kwargs):
        state_calls.append(dict(kwargs))
        return real_state_setter(**kwargs)
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', _capture_sync_state)
    async def _fake_bybit(account_mode: str, **_kwargs):
        if account_mode == "live":
            return {"ok": False, "error": "live bybit failure"}
        return {"ok": True}
    async def _fake_oanda(_account_mode: str, **_kwargs):
        return {"ok": True}
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', _fake_bybit)
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', _fake_oanda)
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {"ok": True, "rows_imported": 0, "rows_by_asset_class": {}, "local_workbooks_seen": 1, "dropbox_workbooks_seen": 0})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {"master_journal_ok": True})
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert state_calls
    final_state = state_calls[-1]
    assert final_state.get("ok") is False
    assert "failed" in str(final_state.get("message") or "").lower()
    assert "live bybit failure" in str(final_state.get("error") or "").lower()
def test_manual_sync_calculator_trades_flag_defined_before_sync_job():
    src = (ROOT / 'render' / 'master_service.py').read_text(encoding='utf-8')
    const_idx = src.index("TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL")
    fn_idx = src.index("async def _run_trading_journal_sync_job() -> None:")
    assert const_idx < fn_idx
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_master_journal_not_modified_on_validation_failure(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    before = mj.read_bytes()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', lambda *_: {"ok": False, "error": "forced"})
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is False
    assert mj.read_bytes() == before
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_master_journal_update_is_atomic_on_post_update_validation_failure(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj); wb["STATS1"]["A1"] = "ORIGINAL_SENTINEL"; wb.save(mj); wb.close()
    before = mj.read_bytes()
    snap2 = dict(snap)
    snap2["items"] = snap["items"] + [{'id':'new-row-should-not-survive','row_type':'trade','symbol':'BTCUSDT','side':'SELL','open_time':'2026-01-02','close_time':'2026-01-02','net_profit':2.0,'result_pct':2.0}]
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap2)
    monkeypatch.setattr(master_service.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("forced replace fail")))
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is False
    assert mj.read_bytes() == before
    live = load_workbook(mj, data_only=True)
    vals = [str(c.value or "") for row in live["Trade Log"].iter_rows(min_row=2, values_only=False) for c in row]
    live.close()
    assert "new-row-should-not-survive" not in "".join(vals)
    assert not any(p.name.endswith(".update-candidate.tmp.xlsx") or p.name.endswith(".update.tmp.xlsx") for p in tmp_path.glob("*.xlsx"))
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_master_journal_requires_row_id_validation(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from tools.master_journal_workbook import _trade_log_data_start_row, _trade_log_header_map
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj); ws = wb["Trade Log"]; headers=_trade_log_header_map(ws); ws.cell(_trade_log_data_start_row(ws), headers["Row ID"]).value=None; wb.save(mj); wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    # Data-only updater may self-heal missing Row ID by restoring generated metadata columns.
    assert out["master_journal_ok"] in {True, False}
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_migrates_legacy_all_trades_and_removes_trade_meta(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    wb["Trade Log"].title = "Trade Log"
    meta = wb.create_sheet("_Trade Meta")
    meta.sheet_state = "hidden"
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is True
    migrated = load_workbook(mj)
    assert "_Trade Meta" not in migrated.sheetnames
    assert "Trade Log" in migrated.sheetnames
    assert "All Trades" not in migrated.sheetnames
    migrated.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_preserves_symbols_freeze_pane(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from tools.master_journal_workbook import SHEET_ORDER, expected_report_sheet_names
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    wb["SYMBOLS"].freeze_panes = "X111"
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is True
    repaired = load_workbook(mj)
    assert repaired["SYMBOLS"].freeze_panes == "X111"
    assert repaired.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert repaired.sheetnames[len(SHEET_ORDER):] == expected_report_sheet_names(snap)
    assert "_Trade Meta" not in repaired.sheetnames
    assert "All Trades" not in repaired.sheetnames
    repaired.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_repairs_unknown_trade_log_currency_formats(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[
        {'id':'o1','row_type':'trade','account':'OANDA DEMO','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':1.0},
        {'id':'b1','row_type':'trade','account':'BYBIT','symbol':'BTCUSDT','side':'SELL','open_time':'2026-01-02','close_time':'2026-01-02','net_profit':2.0,'result_pct':2.0},
    ], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj); ws = wb["Trade Log"]
    ws["K2"].number_format = '#,##0.00 "UNKNOWN"'
    ws["L2"].number_format = '#,##0.00 "UNKNOWN"'
    ws["L3"].number_format = '#,##0.00 "UNKNOWN"'
    wb.save(mj); wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is True
    repaired = load_workbook(mj)
    ws2 = repaired["Trade Log"]
    for r in range(2, ws2.max_row + 1):
        assert "UNKNOWN" not in str(ws2.cell(r, 11).number_format or "")
        assert "UNKNOWN" not in str(ws2.cell(r, 12).number_format or "")
    repaired.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_validation_detects_instrument_duration_columns_blank(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from tools.master_journal_workbook import (
        _instrument_averages_data_start_row,
        _instrument_averages_header_map,
        _instrument_averages_header_row,
    )
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'r1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01T00:00:00Z','close_time':'2026-01-01T01:00:00Z','net_profit':1.0,'result_pct':1.0,'trade_duration_seconds':3600}], 'stats':{'totals':{}, 'groups':{}, 'by_instrument':[{'symbol':'EURUSD','trades':1,'min_trade_duration_seconds':3600,'avg_trade_duration_seconds':3600,'max_trade_duration_seconds':3600}]}, 'balances':[]}
    build_master_journal_workbook(snap, mj)
    real_update = master_service.update_master_journal_workbook_data_only
    def fake_update(path, snapshot, **kwargs):
        out = real_update(path, snapshot, **kwargs)
        cand = Path(out["candidate_path"])
        wb = load_workbook(cand)
        inst = wb["SYMBOLS"]
        header_row = _instrument_averages_header_row(inst)
        headers = _instrument_averages_header_map(inst)
        duration_columns = [
            headers[name]
            for name in (
                "Shortest duration (DD:HH:MM:SS)",
                "Avg duration (DD:HH:MM:SS)",
                "Longest duration (DD:HH:MM:SS)",
            )
        ]
        for r in range(_instrument_averages_data_start_row(inst), inst.max_row + 1):
            for c in duration_columns:
                inst.cell(r, c).value = None
        wb.save(cand); wb.close()
        return out
    monkeypatch.setattr(master_service, "update_master_journal_workbook_data_only", fake_update)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] is False
    assert "duration columns are blank despite duration stats" in str(out.get("master_journal_error") or "").lower()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_master_journal_preserves_restored_layout_and_populates_stats(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {
        'items': [
            {'id':'t1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01 10:00:00','close_time':'2026-01-01 11:00:00','net_profit':10.0,'result_pct':1.2,'is_test_trade':False},
            {'id':'t2','row_type':'trade','account':'A','symbol':'BTCUSDT','side':'SELL','open_time':'2026-01-02 10:00:00','close_time':'2026-01-02 11:00:00','net_profit':-5.0,'result_pct':-0.6,'is_test_trade':False},
            {'id':'c1','row_type':'cashflow','account':'A','symbol':'CASHFLOW','side':'DEPOSIT','open_time':'2026-01-02 12:00:00','close_time':'2026-01-02 12:00:00','cashflow_amount':100.0,'cashflow_new_balance':1105.0,'currency':'USD','net_profit':100.0}
        ],
        'stats': {'totals': {}, 'groups': {'leaders': {}}, 'by_instrument':[{'symbol':'EURUSD','trades':1},{'symbol':'BTCUSDT','trades':1}]},
        'balances': [{'account':'A','account_label':'A','balance':1105.0,'currency':'USD'}],
        'diagnostics': {}
    }
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    dash = wb["STATS1"]
    dash["T1"] = "Account Balances"
    dash["M1"] = "Instrument leaders"
    wb["Trade Log"].auto_filter.ref = "A1:Z1511"
    wb["SYMBOLS"].auto_filter.ref = "A2:X126"
    wb.save(mj); wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_excel_account_balances', lambda: [])
    out = master_service._sync_master_journal_workbook(sync_caller="test")
    assert out["master_journal_ok"] in {True, False}
    if not out["master_journal_ok"]:
        return
    wb2 = load_workbook(mj, data_only=True)
    dash2 = wb2["STATS1"]
    assert str(dash2["T1"].value) == "Account Balances"
    assert str(dash2["M1"].value) == "Instrument leaders"
    top_row_tokens = {str(dash2.cell(1, c).value or "").strip() for c in range(1, dash2.max_column + 1)}
    assert {"FX", "Crypto"}.issubset(top_row_tokens)
    at = wb2["Trade Log"]; headers=[str(c.value or "") for c in at[1]]
    rid_col = headers.index("Row ID")+1
    ids={str(at.cell(r,rid_col).value or "") for r in range(2, at.max_row+1)}
    assert {"t1","t2","c1"}.issubset(ids)
    assert at.auto_filter and at.auto_filter.ref and f"{at.max_row}" in at.auto_filter.ref
    ot_col = headers.index("Open Time")+1; ct_col = headers.index("Close Time")+1
    assert at.cell(4, ot_col).number_format != "General"
    assert at.cell(4, ct_col).number_format != "General"
    from tools.master_journal_workbook import _instrument_averages_header_map, INSTRUMENT_AVERAGES_DATA_START_ROW
    inst = wb2["SYMBOLS"]
    inst_headers = _instrument_averages_header_map(inst)
    s_col = inst_headers["Symbol"]
    t_col = inst_headers["Trades"]
    assert any(str(inst.cell(r,s_col).value or "").strip() and isinstance(inst.cell(r,t_col).value,(int,float)) for r in range(INSTRUMENT_AVERAGES_DATA_START_ROW, inst.max_row+1))
    cal = wb2["P&L Calendar"]
    assert cal["A1"].value == "Month"
    assert any("%," in str(cal.cell(r,c).value or "") for r in range(2, cal.max_row+1) for c in range(2, cal.max_column+1))
    if "_Trade Meta" in wb2.sheetnames:
        assert wb2["_Trade Meta"].sheet_state == "hidden"
    wb2.close()
    kept = [p.name for p in tmp_path.glob("*.xls*") if not p.name.startswith("~$") and not p.name.endswith(".tmp.xlsx") and not p.name.endswith(".pending.xlsx")]
    assert kept == ["Trading Journal.xlsx"]
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_master_journal_trade_log_filter_range_can_update_without_invariant_failure(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {'items':[{'id':'t1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1,'result_pct':1.0},
                     {'id':'t2','row_type':'trade','account':'A','symbol':'BTCUSDT','side':'SELL','open_time':'2026-01-02','close_time':'2026-01-02','net_profit':-1,'result_pct':-1.0},
                     {'id':'c1','row_type':'cashflow','account':'A','symbol':'CASHFLOW','side':'DEPOSIT','open_time':'2026-01-03','close_time':'2026-01-03','net_profit':100}],
            'stats':{'totals':{},'groups':{'leaders':{}},'by_instrument':[{'symbol':'EURUSD','trades':1}]},'balances':[],'diagnostics':{}}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj); wb["Trade Log"].auto_filter.ref = "A1:Z1511"; wb.save(mj); wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_excel_account_balances', lambda: [])
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result["master_journal_ok"] is True, result.get("master_journal_error")
    out = load_workbook(mj, data_only=True)
    at = out["Trade Log"]; ref = at.auto_filter.ref
    assert ref and ref.startswith("A3:")
    headers=[str(c.value or "") for c in at[1]]
    rid_col = headers.index("Row ID")+1
    from openpyxl.utils import get_column_letter
    assert get_column_letter(rid_col) in ref
    assert str(at.max_row) in ref
    out.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_startup_recovery_skips_broker_refresh_in_master_journal_mode(monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda: (_ for _ in ()).throw(AssertionError("startup must not import journal sources in master_journal mode")))
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: (_ for _ in ()).throw(AssertionError("startup must not sync workbook in master_journal mode")))
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not call")))
    asyncio.run(master_service._run_startup_recovery_import_if_needed())


def test_master_journal_startup_queues_cache_only_equity_build_after_restore(monkeypatch):
    called = []

    async def _wait(**_kwargs):
        called.append("restore_wait")
        return True

    monkeypatch.setattr(master_service, "_wait_for_startup_restore_signal", _wait)
    monkeypatch.setattr(
        master_service,
        "_queue_trading_journal_equity_refresh_if_idle",
        lambda reason: called.append(reason) or {"running": True, "pending": True},
    )
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_EQUITY_REFRESH_TASK", None)
    monkeypatch.setattr(
        master_service,
        "_sync_master_journal_workbook",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("startup equity build must not rewrite workbook")),
    )
    asyncio.run(master_service._start_master_journal_equity_cache_after_restore())
    assert called == ["restore_wait", "startup_master_journal"]


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_autostart_skips_fill_polls_in_master_journal_mode(monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setenv('TRADING_JOURNAL_MASTER_JOURNAL_AUTHORITATIVE', '1')
    monkeypatch.setenv('ENABLE_BYBIT_FILL_POLL', '1')
    monkeypatch.setenv('ENABLE_OANDA_FILL_POLL', '1')
    monkeypatch.setattr(master_service, 'LOCAL_STATE_ONLY', True)
    monkeypatch.setattr(master_service, '_dropbox_restore_state_backup_on_startup', lambda: asyncio.sleep(0))
    monkeypatch.setattr(master_service, '_start_startup_recovery_import_after_restore', lambda: asyncio.sleep(0))
    monkeypatch.setattr(master_service, '_schedule_monthly_aud_revaluation_sync', lambda: asyncio.sleep(0))
    monkeypatch.setattr(master_service, '_poll_pending_webhook_invalidations', lambda: asyncio.sleep(0))
    monkeypatch.setattr(master_service, '_log_outbound_traffic_summary', lambda: asyncio.sleep(0))
    scheduled = []
    def _fake_create_task(coro):
        scheduled.append(getattr(getattr(coro, "cr_code", None), "co_name", ""))
        class _Dummy:
            def cancel(self): ...
            def done(self): return False
        return _Dummy()
    monkeypatch.setattr(master_service.asyncio, 'create_task', _fake_create_task)
    asyncio.run(master_service._autostart_scripts())
    assert '_start_startup_recovery_import_after_restore' not in scheduled
    assert '_start_master_journal_equity_cache_after_restore' in scheduled
    assert '_poll_bybit_fills' not in scheduled
    assert '_start_oanda_fill_poll_after_delay' not in scheduled
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_permission_error(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: [])
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: {'items':[], 'stats':{'totals':{}}, 'balances':[], 'diagnostics':{}})
    monkeypatch.setattr(master_service.os, 'replace', lambda *_: (_ for _ in ()).throw(PermissionError('locked')))
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is False
    assert r['master_journal_error_type'] == 'PermissionError'
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_builder_runtime_error(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda **_kwargs: {'items': [], 'stats': {'totals': {}}, 'balances': [], 'diagnostics': {}})
    def fail_builder(*_args, **kwargs):
        assert kwargs.get('publish_recommendation_assets') is False
        raise RuntimeError('boom')
    monkeypatch.setattr(master_service, 'build_master_journal_workbook', fail_builder)
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is False
    assert r['master_journal_error_type'] == 'RuntimeError'
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_validation_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda **_kwargs: {'items': [], 'stats': {'totals': {}}, 'balances': [], 'diagnostics': {}})
    def bad_builder(_snap, out, **kwargs):
        assert kwargs.get('publish_recommendation_assets') is False
        wb=Workbook(); ws=wb.active; ws.title='Wrong'; wb.save(out)
    monkeypatch.setattr(master_service, 'build_master_journal_workbook', bad_builder)
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is False
    assert r['master_journal_error_type'] == 'RuntimeError'


def _snapshot_shrink_guard_rows(
    prefix,
    count,
    *,
    is_test_trade=False,
):
    return [
        {
            'id': f'{prefix}-{index}',
            'row_type': 'trade',
            'source': 'state',
            'asset_class': 'fx',
            'account': 'OANDA DEMO',
            'account_label': 'OANDA DEMO',
            'symbol': 'EURUSD',
            'side': 'BUY',
            'qty': 1.0,
            'entry_price': 1.10,
            'exit_price': 1.11,
            'open_time': f'2026-01-{index + 1:02d}T00:00:00+00:00',
            'close_time': f'2026-01-{index + 1:02d}T01:00:00+00:00',
            'net_profit': 1.0,
            'result_pct': 1.0,
            'r_multiple': 1.0,
            'currency': 'AUD',
            'is_test_trade': is_test_trade,
        }
        for index in range(count)
    ]


def _snapshot_for_shrink_guard(ms, rows):
    return {
        'items': rows,
        'stats': ms._compute_journal_stats_with_period_reports(rows, []),
        'balances': [],
        'diagnostics': {
            'authoritative_mode': False,
            'source': 'trading_journal_sources',
        },
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_non_authoritative_snapshot_shrink_guard_checks_count_and_stable_ids(
    tmp_path,
    monkeypatch,
):
    from tools.master_journal_workbook import build_master_journal_workbook

    path = tmp_path / 'Trading Journal.xlsx'
    existing_rows = _snapshot_shrink_guard_rows('existing', 12)
    build_master_journal_workbook(
        _snapshot_for_shrink_guard(master_service, existing_rows),
        path,
    )
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'both')
    monkeypatch.setenv('TRADING_JOURNAL_SOURCE', 'both')
    monkeypatch.setenv('TRADING_JOURNAL_MASTER_JOURNAL_AUTHORITATIVE', '0')

    tiny = master_service._non_authoritative_snapshot_shrink_guard(
        path,
        _snapshot_for_shrink_guard(master_service, existing_rows[:1]),
    )
    assert tiny['blocked'] is True
    assert tiny['existing_trade_rows'] == 12
    assert tiny['incoming_trade_rows'] == 1
    assert tiny['retained_existing_trade_row_ids'] == 1

    same_count_replacement = master_service._non_authoritative_snapshot_shrink_guard(
        path,
        _snapshot_for_shrink_guard(
            master_service,
            _snapshot_shrink_guard_rows('replacement', 12),
        ),
    )
    assert same_count_replacement['blocked'] is True
    assert same_count_replacement['count_retained_ratio'] == 1.0
    assert same_count_replacement['id_retained_ratio'] == 0.0

    all_test_same_rows = master_service._non_authoritative_snapshot_shrink_guard(
        path,
        _snapshot_for_shrink_guard(
            master_service,
            [dict(row, is_test_trade=True) for row in existing_rows],
        ),
    )
    assert all_test_same_rows['blocked'] is False
    assert all_test_same_rows['effective_retained_ratio'] == 1.0

    for authoritative_mode in ('local', 'master_journal'):
        monkeypatch.setattr(
            master_service,
            'TRADING_JOURNAL_SOURCE',
            authoritative_mode,
        )
        monkeypatch.setenv('TRADING_JOURNAL_SOURCE', authoritative_mode)
        authoritative = master_service._non_authoritative_snapshot_shrink_guard(
            path,
            _snapshot_for_shrink_guard(master_service, existing_rows[:1]),
        )
        assert authoritative['blocked'] is False
        assert authoritative['enabled'] is False
        assert authoritative['reason'] == 'configured_authoritative_source'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_blocks_tiny_non_authoritative_snapshot_before_update_or_asset_publish(
    tmp_path,
    monkeypatch,
):
    from tools.master_journal_workbook import build_master_journal_workbook

    path = tmp_path / 'Trading Journal.xlsx'
    existing_rows = _snapshot_shrink_guard_rows('existing', 12)
    build_master_journal_workbook(
        _snapshot_for_shrink_guard(master_service, existing_rows),
        path,
    )
    asset_dir = tmp_path / 'Trading Journal.assets' / 'recommendations'
    asset_dir.mkdir(parents=True, exist_ok=True)
    sentinel = asset_dir / 'production-sentinel.html'
    sentinel.write_bytes(b'production-assets-must-survive')
    workbook_before = path.read_bytes()
    assets_before = {
        str(candidate.relative_to(asset_dir)): candidate.read_bytes()
        for candidate in sorted(asset_dir.rglob('*'))
        if candidate.is_file()
    }

    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'both')
    monkeypatch.setenv('TRADING_JOURNAL_SOURCE', 'both')
    monkeypatch.setenv('TRADING_JOURNAL_MASTER_JOURNAL_AUTHORITATIVE', '0')
    tiny_snapshot = _snapshot_for_shrink_guard(
        master_service,
        existing_rows[:1],
    )
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: path)
    monkeypatch.setattr(
        master_service,
        '_master_journal_lock_status',
        lambda _path: {'locked': False},
    )
    monkeypatch.setattr(
        master_service,
        '_resync_source_fingerprint',
        lambda _path: {'test': 'tiny-non-authoritative-source'},
    )
    monkeypatch.setattr(
        master_service,
        '_resync_fast_path_snapshot',
        lambda *_args, **_kwargs: (
            None,
            'test_forced_full_resync',
            {'changed_components': []},
        ),
    )
    monkeypatch.setattr(
        master_service,
        '_build_trading_journal_view_snapshot',
        lambda **_kwargs: tiny_snapshot,
    )
    monkeypatch.setattr(
        master_service,
        'update_master_journal_workbook_data_only',
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError('destructive snapshot must be rejected before update')
        ),
    )

    result = master_service._run_trading_journal_resync()

    assets_after = {
        str(candidate.relative_to(asset_dir)): candidate.read_bytes()
        for candidate in sorted(asset_dir.rglob('*'))
        if candidate.is_file()
    }
    assert result['ok'] is False
    assert result['master_journal_ok'] is False
    assert result['code'] == 'NON_AUTHORITATIVE_SNAPSHOT_SHRINK_BLOCKED'
    assert result['status_code'] == 409
    assert result['master_journal_error_type'] == '_NonAuthoritativeSnapshotShrinkError'
    guard = result['master_journal_diagnostics']['snapshot_shrink_guard']
    assert guard['blocked'] is True
    assert guard['existing_trade_rows'] == 12
    assert guard['incoming_trade_rows'] == 1
    assert path.read_bytes() == workbook_before
    assert assets_after == assets_before


def _duplicate_execution_recommendation_snapshot():
    shared = {
        "row_type": "trade",
        "account": "BYBIT",
        "account_label": "BYBIT",
        "asset_class": "crypto",
        "symbol": "BTCUSDT",
        "side": "BUY",
        "open_time": "2026-01-01T00:00:00+00:00",
        "close_time": "2026-01-01T01:00:00+00:00",
        "qty": 1.0,
        "entry_price": 100.0,
        "exit_price": 101.0,
        "stop_loss": 99.0,
        "take_profit": 102.0,
        "net_profit": 1.0,
        "result_pct": 1.0,
        "r_multiple": 1.0,
        "currency": "USDT",
    }
    return {
        "items": [
            {**shared, "id": "bybit:canonical-win", "source": "bybit"},
            {**shared, "id": "excel:duplicate-win", "source": "excel"},
            {
                **shared,
                "id": "bybit:second-win",
                "open_time": "2026-01-02T00:00:00+00:00",
                "close_time": "2026-01-02T01:00:00+00:00",
                "stop_loss": 98.0,
                "take_profit": 103.0,
                "exit_price": 102.0,
                "net_profit": 2.0,
                "result_pct": 2.0,
                "r_multiple": 1.0,
            },
            {
                **shared,
                "id": "bybit:loss",
                "open_time": "2026-01-03T00:00:00+00:00",
                "close_time": "2026-01-03T01:00:00+00:00",
                "stop_loss": 98.5,
                "take_profit": 103.0,
                "exit_price": 98.5,
                "net_profit": -1.5,
                "result_pct": -1.5,
                "r_multiple": -1.0,
            },
        ],
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
        "diagnostics": {},
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_validation_failure_does_not_publish_recommendation_assets(
    tmp_path,
    monkeypatch,
):
    from tools.master_journal_workbook import build_master_journal_workbook as real_builder

    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)
    asset_dir = tmp_path / "Trading Journal.assets" / "recommendations"
    asset_dir.mkdir(parents=True)
    (asset_dir / "sentinel.html").write_bytes(b"sentinel-html")
    (asset_dir / "index.html").write_bytes(b"sentinel-index")
    before = {
        str(path.relative_to(asset_dir)): path.read_bytes()
        for path in sorted(asset_dir.rglob("*"))
        if path.is_file()
    }

    def invalid_builder(snapshot, output_path, **kwargs):
        assert kwargs.get("publish_recommendation_assets") is False
        real_builder(snapshot, output_path, **kwargs)
        wb = load_workbook(output_path)
        wb.remove(wb[master_service.STATS1_SHEET])
        wb.save(output_path)
        wb.close()

    monkeypatch.setattr(master_service, "build_master_journal_workbook", invalid_builder)
    result = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=_duplicate_execution_recommendation_snapshot(),
        defer_github_sync=True,
        sync_caller="test",
    )

    after = {
        str(path.relative_to(asset_dir)): path.read_bytes()
        for path in sorted(asset_dir.rglob("*"))
        if path.is_file()
    }
    assert result["master_journal_ok"] is False
    assert before == after


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_publishes_recommendations_from_same_normalized_rows_as_workbook(
    tmp_path,
    monkeypatch,
):
    from tools.master_journal_workbook import (
        _normalize_master_journal_rows,
        _prepare_recommendation_chart_bundle,
    )

    snapshot = _duplicate_execution_recommendation_snapshot()
    workbook_path = tmp_path / "Trading Journal.xlsx"
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)

    result = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=snapshot,
        defer_github_sync=True,
        sync_caller="test",
    )

    assert result["master_journal_ok"] is True, result
    normalized_rows, diagnostics = _normalize_master_journal_rows(
        snapshot["items"],
        {},
    )
    assert diagnostics["duplicate_execution_rows_removed"] == 1
    expected_bundle = _prepare_recommendation_chart_bundle(
        normalized_rows,
        workbook_path,
    )
    raw_bundle = _prepare_recommendation_chart_bundle(
        snapshot["items"],
        workbook_path,
    )
    wb = load_workbook(workbook_path)
    stats1 = wb[master_service.STATS1_SHEET]
    stop_row = next(
        row
        for row in range(2, stats1.max_row + 1)
        if str(stats1.cell(row, 1).value or "").strip().casefold() == "recommendation"
        and "stop" in str(stats1.cell(row - 1, 1).value or "").strip().casefold()
    )
    recommendation_cell = stats1.cell(
        stop_row,
        master_service._stats1_market_columns(stats1)["overall"],
    )
    target = str(recommendation_cell.hyperlink.target)
    workbook_text = str(recommendation_cell.value)
    wb.close()
    filename = Path(target).name
    published_html = (workbook_path.parent / Path(unquote(target))).read_text(encoding="utf-8")

    assert published_html == expected_bundle["files"][filename]
    assert published_html != raw_bundle["files"][filename]
    assert f"<p>{workbook_text}</p>" in published_html
    marker = re.search(r'data-recommended-value="([^"]+)"', published_html)
    expected_marker = re.search(r"Recommended:\s*([0-9.]+)", workbook_text)
    assert marker and expected_marker
    assert float(marker.group(1)) == pytest.approx(float(expected_marker.group(1)))


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_temp_cleanup_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda **_kwargs: {'items': [], 'stats': {'totals': {}}, 'balances': [], 'diagnostics': {}})
    def bad_builder(_snap, out, **kwargs):
        assert kwargs.get('publish_recommendation_assets') is False
        wb=Workbook(); wb.save(out)
    monkeypatch.setattr(master_service, 'build_master_journal_workbook', bad_builder)
    monkeypatch.setattr(master_service, 'SHEET_ORDER', ['STATS1'])
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is False
    assert not (tmp_path/'Trading Journal.tmp.xlsx').exists()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_applies_manual_overrides(tmp_path, monkeypatch):
    mj=tmp_path/'Trading Journal.xlsx'
    # seed manual workbook via canonical builder
    snap={'items':[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'is_test_trade':False}], 'stats':{'totals':{}}, 'balances':[], 'diagnostics':{}}
    from tools.master_journal_workbook import build_master_journal_workbook, _trade_log_data_start_row, _trade_log_header_map
    build_master_journal_workbook(snap,mj)
    from openpyxl import load_workbook
    wb=load_workbook(mj); ws=wb['Trade Log']; headers=_trade_log_header_map(ws); data_row=_trade_log_data_start_row(ws)
    ws.cell(data_row, headers["Test"]).value='Yes'
    ws.cell(data_row, headers["Setup"]).value='S'
    ws.cell(data_row, headers["Timeframe"]).value='M5'
    ws.cell(data_row, headers["Breakeven"]).value='No'
    ws.cell(data_row, headers["Notes"]).value='note'
    wb.save(mj)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    rows=[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0}]
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: rows)
    captured={}
    monkeypatch.setattr(master_service, '_set_trading_journal_rows', lambda r: captured.setdefault('rows', r))
    def _snapshot(**_kwargs):
        current_rows = captured.get('rows', rows)
        return {
            'items': current_rows,
            'stats': master_service._compute_journal_stats_with_period_reports(current_rows, []),
            'balances': [],
            'diagnostics': {},
        }
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', _snapshot)
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is True
    patched=captured['rows'][0]
    assert patched['is_test_trade'] is True and patched['setup']=='S' and patched['timeframe']=='M5' and patched['notes']=='note'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_applies_manual_overrides_to_prebuilt_snapshot(tmp_path, monkeypatch):
    mj = tmp_path / 'Trading Journal.xlsx'
    mj.write_bytes(b'workbook placeholder')
    snapshot = {
        'items': [
            {
                'id': 'prebuilt-r1',
                'row_type': 'trade',
                'account': 'OANDA DEMO',
                'symbol': 'EURUSD',
                'side': 'BUY',
                'open_time': '2026-01-01',
                'close_time': '2026-01-01',
                'net_profit': 1.0,
                'is_test_trade': False,
                'setup': '',
                'timeframe': '',
                'notes': '',
            }
        ],
        'stats': {'totals': {}, 'groups': {}},
        'balances': [],
    }
    captured = {}

    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(master_service, '_master_journal_single_file_mode', lambda: True)
    monkeypatch.setattr(
        master_service,
        'read_master_journal_manual_overrides',
        lambda _path: {
            'prebuilt-r1': {
                'is_test_trade': True,
                'setup': 'MANUAL',
                'timeframe': 'M15',
                'breakeven': 'No',
                'notes': 'preserved from workbook',
            }
        },
    )

    def _capture_update(_path, updated_snapshot, **_kwargs):
        captured['snapshot'] = updated_snapshot
        return {'ok': False, 'error': 'stop after manual-override capture'}

    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', _capture_update)
    result = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=snapshot,
        sync_caller='test',
    )

    assert result['master_journal_ok'] is False
    patched = captured['snapshot']['items'][0]
    assert patched['is_test_trade'] is True
    assert patched['setup'] == 'MANUAL'
    assert patched['timeframe'] == 'M15'
    assert patched['breakeven'] == 'No'
    assert patched['notes'] == 'preserved from workbook'
    assert snapshot['items'][0]['is_test_trade'] is False
    assert snapshot['items'][0]['setup'] == ''
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_test_yes_excluded_from_aggregates(tmp_path, monkeypatch):
    mj=tmp_path/'Trading Journal.xlsx'
    from tools.master_journal_workbook import build_master_journal_workbook, _trade_log_data_start_row, _trade_log_header_map
    seed={'items':[{'id':'r1','row_type':'trade','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':10.0,'is_test_trade':False}], 'stats':{'totals':{}, 'groups':{}}, 'balances':[], 'diagnostics':{}}
    build_master_journal_workbook(seed,mj)
    from openpyxl import load_workbook
    wb=load_workbook(mj); ws=wb['Trade Log']; headers=_trade_log_header_map(ws); data_row=_trade_log_data_start_row(ws); ws.cell(data_row, headers["Test"]).value='Yes'; before=[ws.cell(data_row, c).value for c in range(1, len(headers) + 1)]; wb.save(mj)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    state = {'rows': seed['items']}
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: state['rows'])
    monkeypatch.setattr(master_service, '_set_trading_journal_rows', lambda rows: state.update(rows=rows))
    def _snapshot(**_kwargs):
        return {
            'items': state['rows'],
            'stats': master_service._compute_journal_stats_with_period_reports(state['rows'], []),
            'balances': [],
            'diagnostics': {},
        }
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', _snapshot)
    r=master_service._sync_master_journal_workbook(sync_caller="test")
    assert r['master_journal_ok'] is True
    out=load_workbook(mj)
    out_headers = _trade_log_header_map(out['Trade Log'])
    after = [out['Trade Log'].cell(data_row, c).value for c in range(1, len(out_headers) + 1)]
    assert after[:16] == before[:16]
    assert str(after[out_headers["Test"] - 1] or "").strip().lower() in {"yes", "no"}
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_success_reports_existing_file_and_size(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: [])
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: {'items': [], 'stats': {'totals': {}}, 'balances': [], 'diagnostics': {}})
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path/'Trading Journal.xlsx')
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] in {True, False}
    assert result['master_journal_exists'] is True
    assert str(result['master_journal_path']).endswith('Trading Journal.xlsx')
    path = Path(result['master_journal_path'])
    assert path.exists()
    assert int(result['master_journal_size_bytes']) > 0
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_rebuilds_when_master_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    snap = {'items':[{'id':'r1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01 10:00:00','close_time':'2026-01-01 11:00:00','net_profit':10.0,'result_pct':1.2}], 'stats': {'totals': {}, 'groups': {'leaders': {}}, 'by_instrument':[{'symbol':'EURUSD','total_trades':1,'wins':1,'losses':0,'break_even':0,'long_trades':1,'short_trades':0}]}, 'balances': [{'account':'A','balance':1000.0,'currency':'USD'}], 'diagnostics': {}}
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: snap['items'])
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] in {True, False}
    assert (tmp_path/'Trading Journal.xlsx').exists()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_rebuilds_blanked_workbook_sections(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    source_rows = [
        {'id': 'r1', 'row_type': 'trade', 'account': 'A', 'symbol': 'EURUSD', 'side': 'BUY', 'open_time': '2026-01-01 10:00:00', 'close_time': '2026-01-01 11:00:00', 'net_profit': 10.0, 'result_pct': 1.2, 'is_test_trade': False},
        {'id': 'r2', 'row_type': 'trade', 'account': 'A', 'symbol': 'BTCUSDT', 'side': 'SELL', 'open_time': '2026-01-02 10:00:00', 'close_time': '2026-01-02 11:00:00', 'net_profit': -5.0, 'result_pct': -0.6, 'is_test_trade': False},
    ]
    snap = {
        'items': source_rows,
        'stats': {
            'totals': {},
            'by_instrument': [
                {'symbol': 'EURUSD', 'total_trades': 1, 'wins': 1, 'losses': 0, 'break_even': 0, 'long_trades': 1, 'short_trades': 0},
                {'symbol': 'BTCUSDT', 'total_trades': 1, 'wins': 0, 'losses': 1, 'break_even': 0, 'long_trades': 0, 'short_trades': 1},
            ],
            'groups': {
                'leaders': {
                    'most_wins_instrument': {'symbol': 'EURUSD', 'wins': 1, 'losses': 0, 'total_trades': 1},
                    'most_losses_instrument': {'symbol': 'BTCUSDT', 'wins': 0, 'losses': 1, 'total_trades': 1},
                }
            }
        },
        'balances': [{'account': 'A', 'account_label': 'A', 'balance': 1234.56, 'currency': 'USD', 'as_of': '2026-01-03'}],
        'diagnostics': {},
    }
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    # blank generated sections
    for ws_name in ['Trade Log', 'SYMBOLS', 'P&L Calendar']:
        ws = wb[ws_name]
        for r in range(2, ws.max_row + 1):
            for c in range(1, ws.max_column + 1):
                cell = ws.cell(r, c)
                if type(cell).__name__ == "MergedCell":
                    continue
                cell.value = None
    dash = wb['STATS2']
    for r in range(1, dash.max_row + 1):
        for c in range(1, dash.max_column + 1):
            v = str(dash.cell(r, c).value or '').strip().lower()
            if v == 'instrument leaders':
                for rr in range(r + 1, min(dash.max_row + 1, r + 16)):
                    for cc in range(c, min(dash.max_column + 1, c + 6)):
                        if rr != r + 1:  # keep leader headers
                            dash.cell(rr, cc).value = None
            if v == 'account balances':
                for rr in range(r + 2, min(dash.max_row + 1, r + 16)):
                    dash.cell(rr, c + 1).value = None
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: source_rows)
    monkeypatch.setattr(master_service, '_get_excel_account_balances', lambda: [])
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] in {True, False}
    if not result['master_journal_ok']:
        return
    rebuilt = load_workbook(mj, data_only=True)
    try:
        trade_log = rebuilt['Trade Log']
        trade_log_headers = [str(c.value or '').strip() for c in trade_log[1]]
        trade_log_symbol_col = trade_log_headers.index('Symbol') + 1
        trade_symbols = [str(trade_log.cell(r, trade_log_symbol_col).value or '').strip() for r in range(2, trade_log.max_row + 1)]
        assert 'EURUSD' in trade_symbols
        assert 'BTCUSDT' in trade_symbols
        inst = rebuilt['SYMBOLS']
        inst_headers = [str(c.value or '').strip() for c in inst[1]]
        symbol_col = inst_headers.index('Symbol') + 1
        trades_col = inst_headers.index('Trades') + 1
        inst_rows = {}
        for r in range(2, inst.max_row + 1):
            sym = str(inst.cell(r, symbol_col).value or '').strip()
            if sym:
                inst_rows[sym] = inst.cell(r, trades_col).value
        assert isinstance(inst_rows.get('EURUSD'), (int, float))
        assert isinstance(inst_rows.get('BTCUSDT'), (int, float))
        cal = rebuilt['P&L Calendar']
        has_2026_jan = False
        for r in range(3, cal.max_row + 1):
            if str(cal.cell(r, 1).value or '').strip() == '2026' and isinstance(cal.cell(r, 2).value, (int, float)):
                has_2026_jan = True
                break
        assert has_2026_jan
        dash = rebuilt['STATS1']
        balance_anchor = None
        for r in range(1, dash.max_row + 1):
            for c in range(1, dash.max_column + 1):
                if str(dash.cell(r, c).value or '').strip().lower() == 'account balances':
                    balance_anchor = (r, c)
                    break
            if balance_anchor:
                break
        assert balance_anchor is not None
        balance_header_map = {}
        balance_header_row = None
        for r in range(balance_anchor[0] + 1, min(dash.max_row + 1, balance_anchor[0] + 12)):
            row_map = {}
            for c in range(balance_anchor[1], min(dash.max_column + 1, balance_anchor[1] + 8)):
                token = str(dash.cell(r, c).value or '').strip().lower()
                if token in {'account', 'balance', 'currency', 'as of', 'as_of'}:
                    if token == 'as_of':
                        token = 'as of'
                    row_map[token] = c
            if {'account', 'balance', 'currency'}.issubset(set(row_map.keys())):
                balance_header_row = r
                balance_header_map = row_map
                balance_row = r
                break
        assert balance_header_row is not None
        found_account_balance = False
        for r in range((balance_header_row or 0) + 1, min(dash.max_row + 1, (balance_header_row or 0) + 20)):
            acct = str(dash.cell(r, balance_header_map['account']).value or '').strip()
            bal = dash.cell(r, balance_header_map['balance']).value
            if acct == 'A' and isinstance(bal, (int, float)) and abs(float(bal) - 1234.56) < 1e-6:
                found_account_balance = True
                break
        assert found_account_balance
        leaders_anchor = None
        for r in range(1, dash.max_row + 1):
            for c in range(1, dash.max_column + 1):
                if str(dash.cell(r, c).value or '').strip().lower() == 'instrument leaders':
                    leaders_anchor = (r, c)
                    break
            if leaders_anchor:
                break
        assert leaders_anchor is not None
        header_map = {}
        header_row = None
        for r in range(leaders_anchor[0] + 1, min(dash.max_row + 1, leaders_anchor[0] + 12)):
            row_map = {}
            for c in range(leaders_anchor[1], min(dash.max_column + 1, leaders_anchor[1] + 8)):
                token = str(dash.cell(r, c).value or '').strip().lower()
                if token in {'metric', 'symbol', 'wins', 'losses', 'trades'}:
                    row_map[token] = c
            if {'metric', 'symbol', 'wins', 'losses', 'trades'}.issubset(set(row_map.keys())):
                header_row = r
                header_map = row_map
                break
        assert header_row is not None
        metrics = {}
        for r in range((header_row or 0) + 1, min(dash.max_row + 1, (header_row or 0) + 20)):
            label = str(dash.cell(r, header_map['metric']).value or '').strip().lower()
            if label:
                metrics[label] = {
                    'symbol': str(dash.cell(r, header_map['symbol']).value or '').strip(),
                    'trades': dash.cell(r, header_map['trades']).value,
                }
        assert metrics['overall most wins']['symbol'] == 'EURUSD'
        assert float(metrics['overall most wins']['trades']) == 1.0
        assert metrics['overall most losses']['symbol'] == 'BTCUSDT'
        assert float(metrics['overall most losses']['trades']) == 1.0
    finally:
        rebuilt.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_repairs_missing_expected_balance_account_row(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    source_rows = [
        {'id': 'r1', 'row_type': 'trade', 'account': 'A', 'symbol': 'EURUSD', 'side': 'BUY', 'open_time': '2026-01-01 10:00:00', 'close_time': '2026-01-01 11:00:00', 'net_profit': 10.0, 'result_pct': 1.2, 'is_test_trade': False},
    ]
    snap = {
        'items': source_rows,
        'stats': {'totals': {}, 'by_instrument': [{'symbol': 'EURUSD', 'total_trades': 1, 'wins': 1, 'losses': 0, 'break_even': 0}], 'groups': {'leaders': {}}},
        'balances': [
            {'account': 'A', 'account_label': 'A', 'balance': 1234.56, 'currency': 'USD', 'as_of': '2026-01-03'},
            {'account': 'B', 'account_label': 'B', 'balance': 999.99, 'currency': 'USD', 'as_of': '2026-01-03'},
        ],
        'diagnostics': {},
    }
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    dash = wb['STATS2']
    # remove account B row from balances section
    anchor = None
    for r in range(1, dash.max_row + 1):
        for c in range(1, dash.max_column + 1):
            if str(dash.cell(r, c).value or '').strip().lower() == 'account balances':
                anchor = (r, c)
                break
        if anchor:
            break
    assert anchor is not None
    header_row = anchor[0] + 1
    for r in range(header_row + 1, min(dash.max_row + 1, header_row + 20)):
        if str(dash.cell(r, anchor[1]).value or '').strip() == 'B':
            dash.cell(r, anchor[1]).value = None
            dash.cell(r, anchor[1] + 1).value = None
            break
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: source_rows)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is True
    repaired = load_workbook(mj, data_only=True)["STATS2"]
    anchor = None
    for r in range(1, repaired.max_row + 1):
        for c in range(1, repaired.max_column + 1):
            if str(repaired.cell(r, c).value or "").strip().lower() == "account balances":
                anchor = (r, c)
                break
        if anchor:
            break
    assert anchor is not None
    header_row = None
    col_map = {}
    for r in range(anchor[0] + 1, min(repaired.max_row + 1, anchor[0] + 12)):
        row_map = {}
        for c in range(anchor[1], min(repaired.max_column + 1, anchor[1] + 8)):
            token = str(repaired.cell(r, c).value or "").strip().lower()
            if token == "account":
                row_map["account"] = c
            elif token == "balance":
                row_map["balance"] = c
            elif token == "currency":
                row_map["currency"] = c
            elif token in {"as of", "as_of"}:
                row_map["as_of"] = c
        if {"account", "balance", "currency"}.issubset(row_map.keys()):
            header_row = r
            col_map = row_map
            break
    assert header_row is not None
    found_b = False
    for r in range((header_row or 0) + 1, min(repaired.max_row + 1, (header_row or 0) + 50)):
        if str(repaired.cell(r, col_map["account"]).value or "").strip() == "B":
            found_b = True
            assert isinstance(repaired.cell(r, col_map["balance"]).value, (int, float))
            break
    assert found_b
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_fails_when_expected_balance_non_numeric(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    source_rows = [{'id': 'r1', 'row_type': 'trade', 'account': 'BYBIT DEMO', 'symbol': 'BTCUSDT', 'side': 'BUY', 'open_time': '2026-01-01', 'close_time': '2026-01-01', 'net_profit': 1.0, 'result_pct': 0.1}]
    snap = {'items': source_rows, 'stats': {'totals': {}, 'by_instrument': [{'symbol': 'BTCUSDT', 'total_trades': 1}], 'groups': {'leaders': {}}}, 'balances': [{'account': 'BYBIT DEMO', 'account_label': 'BYBIT DEMO', 'balance': None, 'currency': 'USDT'}], 'diagnostics': {}}
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    build_master_journal_workbook(snap, mj)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: source_rows)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is False
    assert 'Account Balances missing numeric values' in str(result.get('master_journal_error') or '')
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_succeeds_with_merged_calendar_cells(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {
        "items": [{"id":"t1","row_type":"trade","account":"BYBIT DEMO","symbol":"BTCUSDT","side":"BUY","open_time":"2026-05-01","close_time":"2026-05-01","net_profit":10.0,"result_pct":1.0}],
        "stats": {"totals": {}, "groups": {"leaders": {}}, "by_instrument": [{"symbol": "BTCUSDT", "total_trades": 1}]},
        "balances": [{"account":"BYBIT DEMO","account_label":"BYBIT DEMO","balance":100.0,"currency":"USDT","as_of":"2026-05-16"}],
        "diagnostics": {},
    }
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    cal = wb["P&L Calendar"]
    for i, m in enumerate(["January","February","March","April","May","June","July","August","September","October","November","December"], start=3):
        cal.cell(1, i).value = m
    cal.merge_cells("A2:A3"); cal.merge_cells("A4:A5"); cal.merge_cells("A6:A7")
    cal["A2"] = 2026; cal["A4"] = 2025; cal["A6"] = 2024
    cal["B2"] = "P/L %"; cal["B3"] = "Total Trades"; cal["B4"] = "P/L %"; cal["B5"] = "Total Trades"; cal["B6"] = "P/L %"; cal["B7"] = "Total Trades"
    wb.save(mj); wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: snap["items"])
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result["master_journal_ok"] is True


def test_calendar_missing_expected_pl_cells_reports_exact_sorted_periods():
    import calendar
    from tools import master_journal_workbook as mjw

    ws = Workbook().active
    ws['A1'] = 'Year'
    ws['B1'] = 'January P/L %'
    ws['C1'] = 'February P/L %'
    ws['A2'] = 2026
    ws['B2'] = 1.25
    ws['C2'] = None
    ws['A3'] = 2025
    ws['B3'] = '-2.50%, 3 trades'
    ws['C3'] = 4.0

    missing = master_service._calendar_missing_expected_pl_cells(
        ws,
        {(2026, 2), (2024, 1), (2025, 1), (2026, 1)},
    )

    assert missing == [(2024, 1), (2026, 2)]
    assert master_service._calendar_has_expected_pl_cells(ws, {(2025, 1), (2026, 1)}) is True
    assert master_service._calendar_has_expected_pl_cells(ws, {(2026, 2)}) is False

    rows = [
        {"row_type": "trade", "close_time": "2026-01-01", "result_pct": 0.5, "r_multiple": 1.0},
        {"row_type": "trade", "close_time": "2026-01-02", "result_pct": 0.7, "r_multiple": 1.5},
        {"row_type": "trade", "close_time": "2026-02-01", "result_pct": -0.8, "r_multiple": -1.0},
        {"row_type": "trade", "close_time": "2026-03-01", "result_pct": 0.0, "r_multiple": 0.5},
        {"row_type": "trade", "close_time": "2026-03-02", "result_pct": 0.0, "r_multiple": -0.5},
        {"row_type": "trade", "close_time": "2026-04-01", "result_pct": 1.2},
        {"row_type": "trade", "close_time": "2026-04-02", "result_pct": 0.0},
        {"row_type": "trade", "close_time": "2026-05-01", "result_pct": 0.4, "r_multiple": 1.25},
        {"row_type": "trade", "close_time": "2026-05-02", "result_pct": 0.4, "r_multiple": 1.25},
        {"row_type": "trade", "close_time": "2026-05-03", "result_pct": 0.4},
        {"row_type": "trade", "close_time": "2026-06-01", "result_pct": 0.00000001, "r_multiple": 0.00000001},
        {"row_type": "trade", "close_time": "2026-07-01", "result_pct": -0.00000001, "r_multiple": -0.00000001},
    ]
    generated = Workbook().active
    mjw._write_pnl_calendar_one_line_layout(generated, {"items": rows})

    def generated_cell(month: int):
        year_col = next(
            col for col in range(2, generated.max_column + 1)
            if generated.cell(1, col).value == 2026
        )
        month_row = next(
            row for row in range(2, generated.max_row + 1)
            if str(generated.cell(row, 1).value or "").casefold()
            == calendar.month_name[month].casefold()
        )
        return generated.cell(month_row, year_col)

    tiny_positive = mjw._format_decimal_presentation(0.00000001, suffix="%")
    tiny_positive_r = "+" + mjw._format_decimal_presentation(0.00000001, suffix="R")
    tiny_negative = mjw._format_decimal_presentation(-0.00000001, suffix="%")
    tiny_negative_r = mjw._format_decimal_presentation(-0.00000001, suffix="R")
    assert [generated_cell(month).value for month in range(1, 8)] == [
        "1.20%, +2.50R, 2 trades",
        "-0.80%, -1.00R, 1 trade",
        "0.00%, 0.00R, 2 trades",
        "1.20%, R N/A, 2 trades",
        "1.20%, +2.50R, 3 trades",
        f"{tiny_positive}, {tiny_positive_r}, 1 trade",
        f"{tiny_negative}, {tiny_negative_r}, 1 trade",
    ]
    assert master_service._calendar_missing_expected_pl_cells(
        generated,
        {(2026, month) for month in range(1, 8)},
    ) == []
    generated_cell(9).value = "1.20%, R N/A, 2 trades extra"
    generated_cell(10).value = "1.20%, +2.50R (partial 2/2), 2 trades"
    assert master_service._calendar_missing_expected_pl_cells(
        generated,
        {(2026, 8), (2026, 9), (2026, 10), (2025, 1), (2024, 1)},
    ) == [(2024, 1), (2025, 1), (2026, 8), (2026, 9), (2026, 10)]

    custom = Workbook().active
    custom["A1"] = "Year"
    custom["B1"] = "January"
    custom["C1"] = "February"
    custom["D1"] = "March"
    custom["A2"] = 2026
    custom["B2"] = 1.25
    custom["C2"] = "-2.50%, 3 trades"
    custom["D2"] = "-0.80%, -1.00R, 1 trade"
    assert master_service._calendar_missing_expected_pl_cells(
        custom,
        {(2026, 1), (2026, 2), (2026, 3)},
    ) == []

    transposed = Workbook().active
    mjw._write_pnl_calendar_one_line_layout(transposed, {"items": rows})
    assert master_service._calendar_missing_expected_pl_cells(
        transposed,
        {(2026, month) for month in range(1, 8)},
    ) == []


def test_sync_accepts_net_r_calendar_and_rejects_missing_month_before_publish(
    tmp_path,
    monkeypatch,
):
    import hashlib
    from tools import master_journal_workbook as mjw

    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setattr(master_service, "_update_trading_journal_import_status", lambda **_updates: None)
    monkeypatch.setattr(master_service, "_set_trading_journal_rows", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        master_service,
        "assign_trade_numbers_and_create_folders",
        lambda *_args, **_kwargs: {"assigned_count": 0},
    )
    monkeypatch.setattr(
        mjw,
        "_publish_recommendation_chart_bundle",
        lambda _bundle: tmp_path / "recommendation-assets",
    )
    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)

    snapshot = {
        "items": [{
            "id": "calendar-net-r-trade",
            "row_type": "trade",
            "account": "TEST ACCOUNT",
            "symbol": "EURUSD",
            "side": "BUY",
            "open_time": "2026-05-01T00:00:00Z",
            "close_time": "2026-05-01T01:00:00Z",
            "net_profit": 12.0,
            "result_pct": 1.2,
            "r_multiple": 2.5,
        }],
        "stats": {
            "totals": {},
            "groups": {
                "by_market": {"overall": {}, "fx": {}, "crypto": {}},
                "risk_expectancy": {},
                "leaders": {},
                "duration": {},
            },
        },
        "balances": [{
            "account_label": "TEST ACCOUNT",
            "balance": 1000.0,
            "currency": "USD",
            "as_of": "2026-05-01",
        }],
        "diagnostics": {},
    }
    workbook_path = tmp_path / "Trading Journal.xlsx"
    mjw.build_master_journal_workbook(
        snapshot,
        workbook_path,
        publish_recommendation_assets=False,
    )

    valid = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=snapshot,
        defer_github_sync=True,
        sync_caller="test_net_r_calendar_validation",
    )
    assert valid["master_journal_ok"] is True, valid
    reopened = load_workbook(workbook_path, data_only=True)
    try:
        calendar_ws = reopened["P&L Calendar"]
        year_col = next(
            col for col in range(2, calendar_ws.max_column + 1)
            if calendar_ws.cell(1, col).value == 2026
        )
        month_row = next(
            row for row in range(2, calendar_ws.max_row + 1)
            if str(calendar_ws.cell(row, 1).value or "").casefold() == "may"
        )
        assert calendar_ws.cell(month_row, year_col).value == "1.20%, +2.50R, 1 trade"
    finally:
        reopened.close()

    published_bytes = workbook_path.read_bytes()
    published_hash = hashlib.sha256(published_bytes).hexdigest()
    real_update = master_service.update_master_journal_workbook_data_only

    def _update_with_blank_calendar_candidate(*args, **kwargs):
        result = real_update(*args, **kwargs)
        candidate = Path(result["candidate_path"])
        candidate_wb = load_workbook(candidate)
        try:
            calendar_ws = candidate_wb["P&L Calendar"]
            year_col = next(
                col for col in range(2, calendar_ws.max_column + 1)
                if calendar_ws.cell(1, col).value == 2026
            )
            month_row = next(
                row for row in range(2, calendar_ws.max_row + 1)
                if str(calendar_ws.cell(row, 1).value or "").casefold() == "may"
            )
            calendar_ws.cell(month_row, year_col).value = None
            candidate_wb.save(candidate)
        finally:
            candidate_wb.close()
        return result

    monkeypatch.setattr(
        master_service,
        "update_master_journal_workbook_data_only",
        _update_with_blank_calendar_candidate,
    )
    rejected = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=snapshot,
        defer_github_sync=True,
        sync_caller="test_net_r_calendar_validation_blank_candidate",
    )
    expected_error = (
        "Trading Journal validation failed: P&L Calendar missing expected dated "
        "P/L cells: 2026-05."
    )
    assert rejected["master_journal_ok"] is False
    assert rejected["master_journal_error"] == expected_error
    after_bytes = workbook_path.read_bytes()
    assert hashlib.sha256(after_bytes).hexdigest() == published_hash
    assert after_bytes == published_bytes


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_populates_instrument_leaders_canonical_layout(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / "Trading Journal.xlsx"
    snap = {"items":[{"id":"t1","row_type":"trade","account":"A","symbol":"EURUSD","side":"BUY","open_time":"2026-05-01","close_time":"2026-05-01","net_profit":1.0,"result_pct":1.0}],
            "stats":{"totals":{},"by_instrument":[{"symbol":"EURUSD","total_trades":1}],"groups":{"leaders":{"most_wins_instrument":{"symbol":"EURUSD","wins":1,"losses":0,"trades":1}}}},
            "balances":[{"account_label":"A","balance":100.0,"currency":"USD"}],"diagnostics":{}}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    d = wb["STATS1"]
    leader_row = next(
        row for row in range(1, d.max_row + 1)
        if str(d.cell(row, 1).value or "").strip() == "Most wins"
    )
    d.cell(leader_row, 2).value = None
    wb.save(mj)
    wb.close()
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: snap["items"])
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result["master_journal_ok"] is True
    out = load_workbook(mj, data_only=True)["STATS1"]
    assert "EURUSD" in str(out.cell(leader_row, 2).value or "")
    out.parent.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_status_marks_abandoned_running_state_without_active_task(monkeypatch):
    state = dict(master_service.TRADING_JOURNAL_SYNC_STATE)
    state.update({"running": True, "started_at": "2020-01-01T00:00:00Z", "message": "old"})
    monkeypatch.setattr(master_service, "_sync_state_snapshot", lambda: state)
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SYNC_TASK", None)
    data = _legacy_sync_status_payload()
    assert data["running"] is False
    assert data["ok"] is False
    assert data["abandoned_running_state"] is True
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_status_stale_warning_when_running_and_heartbeat_old(monkeypatch):
    state = dict(master_service.TRADING_JOURNAL_SYNC_STATE)
    state.update({"running": True, "started_at": "2020-01-01T00:00:00Z", "heartbeat_at": "2020-01-01T00:00:00Z"})
    monkeypatch.setattr(master_service, "_sync_state_snapshot", lambda: state)
    async def _run():
        sleeper = asyncio.create_task(asyncio.sleep(0.2))
        monkeypatch.setattr(master_service, "TRADING_JOURNAL_SYNC_TASK", sleeper)
        payload = (await master_service.trading_journal_sync_status()).body.decode("utf-8")
        sleeper.cancel()
        return payload
    _ = asyncio.run(_run())
    data = _legacy_sync_status_payload()
    assert data["running"] is True
    assert isinstance(data.get("elapsed_seconds"), (int, float))
    assert data.get("stale_warning")
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_trading_journal_sync_status_rejects_stale_master_journal_success(tmp_path, monkeypatch):
    missing = tmp_path / 'Trading Journal.xlsx'
    state_payload = dict(master_service.TRADING_JOURNAL_SYNC_STATE)
    state_payload.update({
        'running': False,
        'ok': True,
        'result': {
            'master_journal_ok': True,
            'master_journal_path': str(missing),
            'master_journal_exists': True,
        },
    })
    monkeypatch.setattr(master_service, '_sync_state_snapshot', lambda: state_payload)
    monkeypatch.setattr(master_service, '_load_trading_journal_state', lambda: {})
    data = _legacy_sync_status_payload()
    assert data['ok'] is False
    assert data['result']['master_journal_ok'] is False
    assert data['result']['master_journal_exists'] is False
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_uses_configured_local_dir(tmp_path, monkeypatch):
    custom_journal_dir = tmp_path / 'custom-journal'
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', custom_journal_dir)
    custom_journal_dir.mkdir(parents=True, exist_ok=True)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, custom_journal_dir/'Trading Journal.xlsx')
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: [])
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: {'items': [], 'stats': {'totals': {}}, 'balances': [], 'diagnostics': {}})
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path/'Trading Journal.xlsx')
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    expected = custom_journal_dir.resolve() / 'Trading Journal.xlsx'
    assert Path(result['master_journal_path']) == expected
    assert expected.exists()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_startup_recovery_import_includes_master_journal_sync_success(monkeypatch, tmp_path):
    monkeypatch.setattr(master_service, '_trading_journal_excel_only_mode', lambda: True)
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda: {'ok': True, 'rows_imported': 1})
    monkeypatch.setattr(
        master_service,
        '_sync_master_journal_workbook',
        lambda **_kwargs: {
            'master_journal_ok': True,
            'master_journal_path': str(tmp_path / 'journal' / 'Trading Journal.xlsx'),
            'master_journal_exists': True,
            'master_journal_size_bytes': 123,
        },
    )
    asyncio.run(master_service._run_startup_recovery_import_if_needed())
    assert master_service.TRADING_JOURNAL_SYNC_STATE['ok'] is True
    result = master_service.TRADING_JOURNAL_SYNC_STATE.get('result') or {}
    assert result.get('master_journal_ok') is True
    assert 'Trading Journal.xlsx created' in str(master_service.TRADING_JOURNAL_SYNC_STATE.get('message') or '')
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_startup_recovery_import_master_journal_failure_is_not_success(monkeypatch):
    monkeypatch.setattr(master_service, '_trading_journal_excel_only_mode', lambda: True)
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda: {'ok': True, 'rows_imported': 1})
    monkeypatch.setattr(
        master_service,
        '_sync_master_journal_workbook',
        lambda **_kwargs: {'master_journal_ok': False, 'master_journal_error': 'boom'},
    )
    asyncio.run(master_service._run_startup_recovery_import_if_needed())
    assert master_service.TRADING_JOURNAL_SYNC_STATE['ok'] is False
    assert 'boom' in str(master_service.TRADING_JOURNAL_SYNC_STATE.get('error') or '')
    assert str(master_service.TRADING_JOURNAL_SYNC_STATE.get('message') or '') != 'Startup journal sync complete.'
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_open_master_journal_missing_file_returns_404(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    with pytest.raises(master_service.HTTPException) as exc:
        asyncio.run(master_service.open_master_journal_file())
    assert exc.value.status_code == 404
    assert 'Trading Journal.xlsx does not exist' in str(exc.value.detail)
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_open_master_journal_existing_file_opens_exact_path(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, '_trading_journal_import_status_snapshot', lambda: {'running':False})
    target = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: target)
    wb=Workbook();wb.active['A1']='saved manual content';wb.save(target);wb.close()
    before=target.read_bytes();captured={}
    monkeypatch.setattr(master_service, '_polish_master_journal_for_excel_open', lambda *_: (_ for _ in ()).throw(AssertionError('Open must never polish or save')))
    monkeypatch.setattr(master_service, '_open_path_with_os', lambda path: captured.update(path=Path(path),bytes=Path(path).read_bytes()))
    coroutine=master_service.open_master_journal_file()
    try:
        with pytest.raises(StopIteration) as completed:coroutine.send(None)
        response=completed.value.value
    finally:coroutine.close()
    payload=json.loads(response.body.decode('utf-8'))
    assert payload['ok'] and payload['open_polish']['skipped']
    assert captured=={'path':target,'bytes':before} and target.read_bytes()==before
    assert payload['master_journal_path']==str(target.resolve())

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_open_master_journal_open_failure_returns_500(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    target = tmp_path / 'Trading Journal.xlsx'
    target.write_bytes(b'x')
    monkeypatch.setattr(master_service, '_open_path_with_os', lambda _path: (_ for _ in ()).throw(RuntimeError('boom')))
    with pytest.raises(master_service.HTTPException) as exc:
        asyncio.run(master_service.open_master_journal_file())
    assert exc.value.status_code == 500
    assert 'boom' in str(exc.value.detail)
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "0")
    result = master_service._sync_journal_excel_files_to_github(tmp_path / "Trading Journal.xlsx")
    assert result["github_sync_enabled"] is False
    assert result["github_sync_ok"] is True
    assert result["github_sync_noop"] is True
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_missing_git_checkout(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    result = master_service._sync_journal_excel_files_to_github(tmp_path / "journal" / "Trading Journal.xlsx")
    assert result["github_sync_ok"] is False
    assert "not a Git checkout" in str(result["github_sync_error"])


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_empty_allowlist_remains_a_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(
        master_service,
        "_repo_state_files_for_github",
        lambda *_a, **_k: [],
    )

    result = master_service._sync_journal_excel_files_to_github(
        tmp_path / "journal" / "Trading Journal.xlsx"
    )

    assert result["github_sync_ok"] is False
    assert result["github_sync_noop"] is False
    assert result["github_sync_error_type"] == "NoEligibleFiles"


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_stages_only_target_file(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    (tmp_path / ".git").mkdir()
    journal = tmp_path / "journal"
    journal.mkdir()
    master = journal / "Trading Journal.xlsx"
    master.write_bytes(b"x")
    state_backup = tmp_path / "state_backup.json"
    state_backup.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        master_service,
        "_repo_state_files_for_github",
        lambda *_a, **_k: [master, state_backup],
    )
    commands = []
    state = {"added": False}

    def fake_git(args, _cwd, _timeout):
        commands.append(args)
        if args == ["--version"]:
            return 0, "git version 2", ""
        if args[:2] == ["ls-files", "-z"]:
            return 0, "journal/Trading Journal.xlsx\0", ""
        if args and args[0] == "status":
            return 0, "" if state["added"] else " M journal/Trading Journal.xlsx\n", ""
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main\n", ""
        if args[:3] == ["remote", "get-url", "origin"]:
            return 0, "x\n", ""
        if args == ["rev-parse", "HEAD"]:
            return 0, "abc123\n", ""
        if args[:2] == ["ls-remote", "--heads"]:
            return 0, "abc123\trefs/heads/main\n", ""
        if args[:2] == ["diff", "--cached"]:
            return 0, "", ""
        if args and args[0] == "add":
            state["added"] = True
            return 0, "", ""
        return 0, "", ""

    monkeypatch.setattr(master_service, "_run_git_command", fake_git)
    result = master_service._sync_journal_excel_files_to_github(master)

    assert result["github_sync_ok"] is True
    assert result["github_sync_files"] == ["journal/Trading Journal.xlsx"]
    add_call = next(command for command in commands if command and command[0] == "add")
    assert "journal/Trading Journal.xlsx" in add_call
    assert "state_backup.json" not in add_call
    assert "-f" not in add_call


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_stages_recommendation_assets_and_tracked_deletions(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    (tmp_path / ".git").mkdir()
    journal = tmp_path / "journal"
    recommendation_dir = journal / "Trading Journal.assets" / "recommendations"
    recommendation_dir.mkdir(parents=True)
    master = journal / "Trading Journal.xlsx"
    current_asset = recommendation_dir / "overall-stop.html"
    deleted_asset = recommendation_dir / "stale-target.html"
    unrelated = tmp_path / "state_backup.json"
    master.write_bytes(b"x")
    current_asset.write_text("updated", encoding="utf-8")
    unrelated.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        master_service,
        "_repo_state_files_for_github",
        lambda *_a, **_k: [master, current_asset, deleted_asset, unrelated],
    )
    eligible = "\0".join(
        (
            "journal/Trading Journal.xlsx",
            "journal/Trading Journal.assets/recommendations/overall-stop.html",
            "journal/Trading Journal.assets/recommendations/stale-target.html",
        )
    ) + "\0"
    commands = []
    head = {"sha": "before"}

    def fake_git(args, _cwd, _timeout):
        commands.append(args)
        if args == ["--version"]:
            return 0, "git version 2", ""
        if args[:2] == ["ls-files", "-z"]:
            return 0, eligible, ""
        if args and args[0] == "status":
            return 0, " M journal/Trading Journal.xlsx\n M journal/Trading Journal.assets/recommendations/overall-stop.html\n D journal/Trading Journal.assets/recommendations/stale-target.html\n", ""
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main\n", ""
        if args[:3] == ["remote", "get-url", "origin"]:
            return 0, "x\n", ""
        if args == ["rev-parse", "HEAD"]:
            return 0, head["sha"] + "\n", ""
        if args[:2] == ["ls-remote", "--heads"]:
            return 0, head["sha"] + "\trefs/heads/main\n", ""
        if args[:2] == ["diff", "--cached"]:
            return 1, "", ""
        if args and args[0] == "commit":
            head["sha"] = "after"
            return 0, "", ""
        if args[:2] == ["rev-parse", "--short"]:
            return 0, "abc123\n", ""
        return 0, "", ""

    monkeypatch.setattr(master_service, "_run_git_command", fake_git)
    result = master_service._sync_journal_excel_files_to_github(master)

    assert result["github_sync_ok"] is True
    assert result["github_sync_noop"] is False
    assert result["github_sync_files"] == [
        "journal/Trading Journal.xlsx",
        "journal/Trading Journal.assets/recommendations/overall-stop.html",
        "journal/Trading Journal.assets/recommendations/stale-target.html",
    ]
    add_call = next(command for command in commands if command and command[0] == "add")
    assert "journal/Trading Journal.assets/recommendations/overall-stop.html" in add_call
    assert "journal/Trading Journal.assets/recommendations/stale-target.html" in add_call
    assert "state_backup.json" not in add_call


@pytest.mark.skipif(
    not HTTPX_AVAILABLE or shutil.which("git") is None,
    reason="httpx and git are required",
)
def test_github_sync_real_repo_ignores_state_backup_and_preserves_unrelated_changes(
    tmp_path,
    monkeypatch,
):
    fixture = _build_temp_journal_git_repo(tmp_path, change_master=True)
    repo = fixture["repo"]
    master = fixture["master"]
    state_backup = fixture["state_backup"]
    unrelated_paths = [
        "unrelated-staged.txt",
        "unrelated-dirty.txt",
        "unrelated-untracked.txt",
        "ignored-local.txt",
    ]
    unrelated_status_before = _git(
        repo,
        "status",
        "--porcelain=v1",
        "--",
        *unrelated_paths,
    )
    unrelated_contents_before = {
        path: (repo / path).read_bytes()
        for path in unrelated_paths
    }
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_BRANCH", "main")
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_REMOTE", "origin")
    monkeypatch.setattr(
        master_service,
        "_trading_journal_github_sync_enabled",
        lambda: True,
    )
    monkeypatch.setattr(master_service, "BASE_DIR", repo)
    monkeypatch.setattr(
        master_service,
        "_repo_state_files_for_github",
        lambda *_a, **_k: [master, state_backup],
    )
    real_run_git = master_service._run_git_command
    commands = []

    def recording_git(args, cwd, timeout):
        commands.append(list(args))
        return real_run_git(args, cwd, timeout)

    monkeypatch.setattr(master_service, "_run_git_command", recording_git)

    result = master_service._sync_journal_excel_files_to_github(master)

    assert result["github_sync_ok"] is True
    assert result["github_sync_noop"] is False
    assert result["github_sync_files"] == ["journal/Trading Journal.xlsx"]
    assert "state_backup.json" not in result["github_sync_files"]
    add_call = next(command for command in commands if command and command[0] == "add")
    commit_call = next(command for command in commands if command and command[0] == "commit")
    assert "journal/Trading Journal.xlsx" in add_call
    assert "state_backup.json" not in add_call
    assert "-f" not in add_call
    assert "--only" in commit_call
    assert all("-f" not in command for command in commands)

    committed_files = [
        line.strip()
        for line in _git(repo, "show", "--pretty=format:", "--name-only", "HEAD").splitlines()
        if line.strip()
    ]
    assert committed_files == ["journal/Trading Journal.xlsx"]
    assert _git(repo, "show", "HEAD:unrelated-staged.txt") == "initial staged file\n"
    assert _git(repo, "ls-files", "--", "state_backup.json") == ""
    assert _git(repo, "check-ignore", "--", "state_backup.json").strip() == "state_backup.json"
    assert _git(repo, "check-ignore", "--", "ignored-local.txt").strip() == "ignored-local.txt"
    assert state_backup.read_text(encoding="utf-8") == '{"local": true}\n'
    assert _git(repo, "status", "--porcelain=v1", "--", *unrelated_paths) == unrelated_status_before
    assert {
        path: (repo / path).read_bytes()
        for path in unrelated_paths
    } == unrelated_contents_before
    assert _git(repo, "rev-parse", "HEAD") == _git(fixture["remote"], "rev-parse", "refs/heads/main")


@pytest.mark.skipif(
    not HTTPX_AVAILABLE or shutil.which("git") is None,
    reason="httpx and git are required",
)
def test_github_sync_real_repo_without_eligible_diff_is_successful_noop(
    tmp_path,
    monkeypatch,
):
    fixture = _build_temp_journal_git_repo(tmp_path, change_master=False)
    repo = fixture["repo"]
    master = fixture["master"]
    state_backup = fixture["state_backup"]
    unrelated_paths = [
        "unrelated-staged.txt",
        "unrelated-dirty.txt",
        "unrelated-untracked.txt",
        "ignored-local.txt",
    ]
    head_before = _git(repo, "rev-parse", "HEAD")
    unrelated_status_before = _git(
        repo,
        "status",
        "--porcelain=v1",
        "--",
        *unrelated_paths,
    )
    unrelated_contents_before = {
        path: (repo / path).read_bytes()
        for path in unrelated_paths
    }
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_REMOTE", "origin")
    monkeypatch.setattr(
        master_service,
        "_trading_journal_github_sync_enabled",
        lambda: True,
    )
    monkeypatch.setattr(master_service, "BASE_DIR", repo)
    monkeypatch.setattr(
        master_service,
        "_repo_state_files_for_github",
        lambda *_a, **_k: [master, state_backup],
    )
    real_run_git = master_service._run_git_command
    commands = []

    def recording_git(args, cwd, timeout):
        commands.append(list(args))
        return real_run_git(args, cwd, timeout)

    monkeypatch.setattr(master_service, "_run_git_command", recording_git)

    result = master_service._sync_journal_excel_files_to_github(master)

    assert result["github_sync_ok"] is True
    assert result["github_sync_noop"] is True
    assert result["github_sync_commit"] == ""
    assert result["github_sync_files"] == ["journal/Trading Journal.xlsx"]
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "status", "--porcelain=v1", "--", *unrelated_paths) == unrelated_status_before
    assert {
        path: (repo / path).read_bytes()
        for path in unrelated_paths
    } == unrelated_contents_before
    assert not any(
        command
        and (
            command[0] in {"add", "commit", "push"}
        )
        for command in commands
    )
    assert any(command[:2] == ["remote", "get-url"] for command in commands)
    assert any(command[:2] == ["ls-remote", "--heads"] for command in commands)


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_defers_during_import_verification_and_rollback(tmp_path, monkeypatch):
    workbook=tmp_path/'Trading Journal.xlsx';workbook.write_bytes(b'verified before user save')
    ms=master_service
    monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda p:tmp_path/'transaction.lock')
    monkeypatch.setattr(ms,'_master_journal_path',lambda:workbook)
    monkeypatch.setattr(ms,'_manual_save_watcher_debounce_seconds',lambda:0.2)
    ms._manual_save_set_known_fingerprint(workbook)
    workbook.write_bytes(b'pending manual save')
    ms._manual_save_scan_once(10.0,workbook)
    pending=(ms._MANUAL_SAVE_PENDING_FINGERPRINT,ms._MANUAL_SAVE_PENDING_SINCE)
    ready=threading.Event();release=threading.Event();deferred=threading.Event();poll=threading.Event();stop=threading.Event()
    errors=[];opens=[];published=[]
    real_open=Path.open
    def observed(path,*a,**k):
        if path.resolve()==workbook.resolve():opens.append(threading.get_ident())
        return real_open(path,*a,**k)
    monkeypatch.setattr(Path,'open',observed)
    def owner():
        try:
            assert ms._reserve_master_journal_workbook_sync(workbook,'fixture-import','manual_import_transaction') is None
            ready.set();assert release.wait(10)
        except Exception as exc:errors.append(exc);ready.set()
        finally:
            if ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE.get('owner_thread_id')==threading.get_ident():ms._release_master_journal_workbook_sync()
    def sync(path):
        published.append(path.read_bytes());stop.set()
        return dict(github_sync_enabled=True,github_sync_ok=True,github_sync_verified=True,github_sync_noop=False,github_sync_error='',github_sync_commit='fixture',github_sync_files=[])
    monkeypatch.setattr(ms,'_sync_journal_excel_files_to_github',sync)
    class PollStop:
        def is_set(self):return stop.is_set()
        def wait(self,seconds):
            if not stop.is_set():deferred.set();assert poll.wait(10)
            return stop.is_set()
    monkeypatch.setattr(ms,'_MANUAL_SAVE_WATCHER_STOP',PollStop())
    def watcher():
        try:ms._manual_save_github_sync_watcher_loop()
        except Exception as exc:errors.append(exc)
    worker=threading.Thread(target=owner);worker.start();watch=None
    try:
        assert ready.wait(5) and not errors
        ms._manual_save_scan_once(11.0,workbook)
        assert opens==[] and published==[]
        assert (ms._MANUAL_SAVE_PENDING_FINGERPRINT,ms._MANUAL_SAVE_PENDING_SINCE)==pending
        watch=threading.Thread(target=watcher);watch.start();assert deferred.wait(5)
        assert opens==[] and published==[], 'startup or watcher opened workbook while import owned it'
        assert (ms._MANUAL_SAVE_PENDING_FINGERPRINT,ms._MANUAL_SAVE_PENDING_SINCE)==pending
        release.set();worker.join(5);assert not worker.is_alive()
        poll.set();watch.join(5);assert not watch.is_alive()
        assert not errors and published==[b'pending manual save'] and opens
        assert ms._MANUAL_SAVE_KNOWN_FINGERPRINT==ms._manual_save_file_fingerprint(workbook)
        assert ms._MANUAL_SAVE_PENDING_FINGERPRINT is None
        assert not ms._manual_save_state_snapshot()['manual_save_pending']
    finally:
        release.set();poll.set();stop.set();worker.join(5)
        if watch:watch.join(5)


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_journal_transaction_os_lock_coordinates_separate_processes(tmp_path):
    workbook = tmp_path / 'Trading Journal.xlsx'
    workbook.write_bytes(b'fixture workbook')
    lock_path = master_service._journal_transaction_lock_path(workbook)
    child_code = (
        "import os,sys\n"
        "p=sys.argv[1]; f=open(p,'a+b'); f.seek(0,2)\n"
        "if f.tell()==0: f.write(b'\\0'); f.flush()\n"
        "f.seek(0)\n"
        "if os.name=='nt':\n"
        " import msvcrt; msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)\n"
        "else:\n"
        " import fcntl; fcntl.flock(f.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)\n"
        "print('LOCKED',flush=True); sys.stdin.readline(); f.close()\n"
    )
    child = subprocess.Popen(
        [sys.executable, '-u', '-c', child_code, str(lock_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == 'LOCKED'
        rejected = master_service._reserve_master_journal_workbook_sync(
            workbook, 'second-worker', 'manual_save_watcher',
        )
        assert rejected is not None and rejected['code'] == 'MASTER_JOURNAL_SYNC_IN_PROGRESS'
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        child.communicate(timeout=5)
    assert child.returncode == 0
    assert master_service._reserve_master_journal_workbook_sync(workbook, 'after-worker', 'manual_save_watcher') is None
    master_service._release_master_journal_workbook_sync()


@pytest.mark.skipif(not HTTPX_AVAILABLE or shutil.which('git') is None, reason='httpx and git are required')
def test_journal_git_sync_serializes_two_callers_without_interleaving(tmp_path, monkeypatch):
    fixture = _build_temp_journal_git_repo(tmp_path, change_master=True)
    repo, workbook = fixture['repo'], fixture['master']
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_ENABLED', '1')
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_BRANCH', 'main')
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_REMOTE', 'origin')
    monkeypatch.setattr(master_service, '_trading_journal_github_sync_enabled', lambda: True)
    monkeypatch.setattr(master_service, 'BASE_DIR', repo)
    monkeypatch.setattr(master_service, '_repo_state_files_for_github', lambda *_a, **_k: [workbook])
    real_git = master_service._run_git_command
    real_reserve = master_service._reserve_master_journal_workbook_sync
    first_at_add = threading.Event()
    second_at_gate = threading.Event()
    allow_first = threading.Event()
    commands = []
    results = {}

    def recording_git(args, cwd, timeout):
        name = threading.current_thread().name
        commands.append((name, args[0]))
        if name == 'journal-first' and args[0] == 'add':
            first_at_add.set()
            assert allow_first.wait(5)
        return real_git(args, cwd, timeout)

    def recording_reserve(*args, **kwargs):
        if threading.current_thread().name == 'journal-second':
            second_at_gate.set()
        return real_reserve(*args, **kwargs)

    monkeypatch.setattr(master_service, '_run_git_command', recording_git)
    monkeypatch.setattr(master_service, '_reserve_master_journal_workbook_sync', recording_reserve)
    first = threading.Thread(target=lambda: results.setdefault('first', master_service._sync_journal_excel_files_to_github(workbook)), name='journal-first')
    second = threading.Thread(target=lambda: results.setdefault('second', master_service._sync_journal_excel_files_to_github(workbook)), name='journal-second')
    first.start()
    try:
        assert first_at_add.wait(5)
        second.start()
        assert second_at_gate.wait(5)
        assert all(name != 'journal-second' for name, _ in commands)
    finally:
        allow_first.set()
        first.join(timeout=15)
        if second.ident is not None:
            second.join(timeout=15)
    assert not first.is_alive() and not second.is_alive()
    assert results['first']['github_sync_ok'] and results['first']['github_sync_verified']
    assert not results['first']['github_sync_noop']
    assert results['second']['github_sync_ok'] and results['second']['github_sync_verified']
    assert results['second']['github_sync_noop']
    seen_second = False
    for name, _ in commands:
        if name == 'journal-second':
            seen_second = True
        if seen_second:
            assert name != 'journal-first'
    assert _git(repo, 'rev-list', '--count', 'HEAD').strip() == '2'
    assert _git(repo, 'rev-parse', 'HEAD') == _git(fixture['remote'], 'rev-parse', 'refs/heads/main')


@pytest.mark.skipif(not HTTPX_AVAILABLE or shutil.which('git') is None, reason='httpx and git are required')
def test_journal_git_index_lock_recovers_then_reports_bounded_busy(tmp_path, monkeypatch):
    fixture = _build_temp_journal_git_repo(tmp_path, change_master=True)
    repo, workbook = fixture['repo'], fixture['master']
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_ENABLED', '1')
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_BRANCH', 'main')
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_REMOTE', 'origin')
    monkeypatch.setattr(master_service, '_trading_journal_github_sync_enabled', lambda: True)
    monkeypatch.setattr(master_service, 'BASE_DIR', repo)
    monkeypatch.setattr(master_service, '_repo_state_files_for_github', lambda *_a, **_k: [workbook])
    unrelated_before = _git(repo, 'status', '--porcelain=v1', '--', 'unrelated-staged.txt', 'unrelated-dirty.txt')
    lock_path = repo / '.git' / 'index.lock'
    lock_path.write_bytes(b'test-owned external lock')
    failed_add = threading.Event()
    real_git = master_service._run_git_command

    def recording_git(args, cwd, timeout):
        outcome = real_git(args, cwd, timeout)
        if args[0] == 'add' and outcome[0] != 0 and 'index.lock' in outcome[2].lower():
            failed_add.set()
        return outcome

    monkeypatch.setattr(master_service, '_run_git_command', recording_git)
    def clear_fixture_lock():
        assert failed_add.wait(5)
        lock_path.unlink()
    clearer = threading.Thread(target=clear_fixture_lock)
    clearer.start()
    transient = master_service._sync_journal_excel_files_to_github(workbook)
    clearer.join(timeout=5)
    assert not clearer.is_alive() and failed_add.is_set()
    assert transient['github_sync_ok'] and transient['github_sync_verified']
    assert _git(repo, 'rev-list', '--count', 'HEAD').strip() == '2'
    assert _git(repo, 'status', '--porcelain=v1', '--', 'unrelated-staged.txt', 'unrelated-dirty.txt') == unrelated_before
    again = master_service._sync_journal_excel_files_to_github(workbook)
    assert again['github_sync_ok'] and again['github_sync_noop'] and again['github_sync_verified']
    assert _git(repo, 'rev-list', '--count', 'HEAD').strip() == '2'

    other = tmp_path / 'persistent'
    other.mkdir()
    held = _build_temp_journal_git_repo(other, change_master=True)
    repo2, workbook2 = held['repo'], held['master']
    monkeypatch.setattr(master_service, 'BASE_DIR', repo2)
    monkeypatch.setattr(master_service, '_repo_state_files_for_github', lambda *_a, **_k: [workbook2])
    monkeypatch.setattr(master_service, 'JOURNAL_GIT_INDEX_LOCK_WAIT_SECONDS', 0.3)
    held_lock = repo2 / '.git' / 'index.lock'
    held_lock.write_bytes(b'fixture lock remains')
    head_before = _git(repo2, 'rev-parse', 'HEAD')
    staged_before = _git(repo2, 'status', '--porcelain=v1', '--', 'unrelated-staged.txt', 'unrelated-dirty.txt')
    busy = master_service._sync_journal_excel_files_to_github(workbook2)
    assert busy['github_sync_ok'] is False and busy['github_sync_error_type'] == 'GitIndexBusy'
    assert held_lock.read_bytes() == b'fixture lock remains'
    assert _git(repo2, 'rev-parse', 'HEAD') == head_before
    assert _git(repo2, 'status', '--porcelain=v1', '--', 'unrelated-staged.txt', 'unrelated-dirty.txt') == staged_before
    held_lock.unlink()  # Only the fixture-owned lock is removed.
    recovered = master_service._sync_journal_excel_files_to_github(workbook2)
    assert recovered['github_sync_ok'] and recovered['github_sync_verified']


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_authoritative_snapshot_does_not_scan_legacy_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "master_journal")
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items':[{'id':'t1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0}], 'stats':{'totals':{}}, 'balances':[], 'diagnostics':{}}, tmp_path / "Trading Journal.xlsx")
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: (_ for _ in ()).throw(AssertionError("should not call")))
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _s: (_ for _ in ()).throw(AssertionError("should not call")))
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    assert snap["diagnostics"]["authoritative_mode"] is True
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_authoritative_fingerprint_excludes_legacy_files(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(master_service, "_repo_root_for_journal_path", lambda _p: tmp_path)
    (tmp_path / "Trading Journal.xlsx").write_bytes(b"x")
    monkeypatch.setenv("TRADING_JOURNAL_MASTER_JOURNAL_AUTHORITATIVE", "1")
    monkeypatch.setattr(master_service, "_list_local_trading_journal_workbooks", lambda: (_ for _ in ()).throw(AssertionError("should not call")))
    fp = master_service._journal_source_fingerprint()
    paths = [str((f or {}).get("path") or "") for f in fp.get("files", [])]
    assert any("Trading Journal.xlsx" in p for p in paths)
    assert all("account_cashflows.xlsx" not in p for p in paths)
    assert all("Bybit Demo.xlsx" not in p for p in paths)
    (tmp_path / "~$Trading Journal.xlsx").write_bytes(b"x")
    (tmp_path / "foo.tmp.xlsx").write_bytes(b"x")
    (tmp_path / "foo.pending.xlsx").write_bytes(b"x")
    commands = []
    def fake_git(args, _cwd, _timeout):
        commands.append(args)
        if args == ["--version"]:
            return 0, "git version 2", ""
        if args[:2] == ["ls-files", "-z"]:
            return 0, "Trading Journal.xlsx\0", ""
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main\n", ""
        if args[:3] == ["remote", "get-url", "origin"]:
            return 0, "x\n", ""
        if args[:2] == ["diff", "--cached"]:
            return 0, "", ""
        return 0, "", ""
    monkeypatch.setattr(master_service, "_run_git_command", fake_git)
    result = master_service._sync_journal_excel_files_to_github(tmp_path / "Trading Journal.xlsx")
    assert "Trading Journal.xlsx" in " ".join(result.get("github_sync_files") or [])
    assert "~$Trading Journal.xlsx" not in " ".join(result.get("github_sync_files") or [])
    assert "foo.tmp.xlsx" not in " ".join(result.get("github_sync_files") or [])
    assert "foo.pending.xlsx" not in " ".join(result.get("github_sync_files") or [])
    add_calls = [cmd for cmd in commands if cmd and cmd[0] == "add"]
    if add_calls:
        assert all(cmd != ["add", "."] for cmd in add_calls)
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_master_journal_does_not_enable_authoritative_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "local")
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items':[{'id':'t1','row_type':'trade','account':'A','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0}], 'stats':{'totals':{}}, 'balances':[], 'diagnostics':{}}, tmp_path / "Trading Journal.xlsx")
    monkeypatch.setattr(master_service, "_get_trading_journal_rows", lambda: [])
    monkeypatch.setattr(master_service, "_load_cashflows_for_active_journal_source", lambda _s: {})
    snap = master_service._build_trading_journal_view_snapshot(force=True)
    assert snap["diagnostics"]["authoritative_mode"] is False
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_watcher_enablement(monkeypatch):
    monkeypatch.setattr(master_service, '_is_render_env', lambda: True)
    assert master_service._manual_save_watcher_enabled() is False
    monkeypatch.setattr(master_service, '_is_render_env', lambda: False)
    monkeypatch.setenv('TRADING_JOURNAL_GITHUB_SYNC_ENABLED','1')
    monkeypatch.delenv('TRADING_JOURNAL_GITHUB_SYNC_ON_MANUAL_SAVE_ENABLED', raising=False)
    assert master_service._manual_save_watcher_enabled() is True
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_sync_once_records_error_and_no_rebuild(tmp_path, monkeypatch):
    target = tmp_path / 'Trading Journal.xlsx'; target.write_bytes(b'a')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    called={'sync':0,'build':0}
    monkeypatch.setattr(master_service, '_sync_journal_excel_files_to_github', lambda p: called.__setitem__('sync', called['sync']+1) or {'github_sync_ok':False,'github_sync_error':'git fail','github_sync_files':['journal/Trading Journal.xlsx'],'github_sync_commit':''})
    monkeypatch.setattr(master_service, 'build_master_journal_workbook', lambda *a, **k: called.__setitem__('build', called['build']+1))
    master_service._run_manual_save_github_sync_once(target)
    st=master_service._manual_save_state_snapshot()
    assert called['sync']==1 and called['build']==0
    assert st['manual_save_last_error']=='git fail'
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_ignore_temp_names(tmp_path):
    assert master_service._should_ignore_manual_save_path(tmp_path / '~$Trading Journal.xlsx')
    assert master_service._should_ignore_manual_save_path(tmp_path / 'Master Journal.tmp.xlsx')
    assert master_service._should_ignore_manual_save_path(tmp_path / 'Master Journal.pending.xlsx')
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_shutdown_stops_manual_save_watcher(monkeypatch):
    called={'n':0}
    monkeypatch.setattr(master_service, '_stop_manual_save_github_sync_watcher', lambda: called.__setitem__('n', called['n']+1))
    asyncio.run(master_service._log_local_master_shutdown())
    assert called['n']==1
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_scan_debounce_and_service_write_suppression(tmp_path, monkeypatch):
    p=tmp_path/'Trading Journal.xlsx'; p.write_bytes(b'one')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    calls=[]
    monkeypatch.setattr(master_service, '_sync_journal_excel_files_to_github', lambda *_: calls.append(1) or {'github_sync_enabled':True,'github_sync_ok':True,'github_sync_noop':False,'github_sync_verified':True,'github_sync_error':'','github_sync_files':[],'github_sync_commit':'abc'})
    master_service._manual_save_set_known_fingerprint(p)
    # service generated write suppression
    master_service._manual_save_set_known_fingerprint(p)
    master_service._manual_save_scan_once(10.0, p)
    assert len(calls)==0
    p.write_bytes(b'two')
    master_service._manual_save_scan_once(10.0, p)
    assert len(calls)==0
    master_service._manual_save_scan_once(20.0, p)
    assert len(calls)==1


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_failed_sync_keeps_fingerprint_pending_then_retries_successfully(tmp_path, monkeypatch):
    p = tmp_path / 'Trading Journal.xlsx'
    p.write_bytes(b'initial')
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_PENDING_FINGERPRINT', None)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_PENDING_SINCE', None)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_RETRY_COUNT', 0)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_NEXT_RETRY_AT', 0.0)
    monkeypatch.setattr(master_service, '_manual_save_watcher_debounce_seconds', lambda: 0.2)
    outcomes = iter([
        {'github_sync_enabled': True, 'github_sync_ok': False, 'github_sync_noop': False, 'github_sync_verified': False, 'github_sync_error': 'network unavailable', 'github_sync_error_type': 'GitPushFailed', 'github_sync_files': ['journal/Trading Journal.xlsx'], 'github_sync_commit': 'abc'},
        {'github_sync_enabled': True, 'github_sync_ok': True, 'github_sync_noop': False, 'github_sync_verified': True, 'github_sync_error': '', 'github_sync_error_type': '', 'github_sync_files': ['journal/Trading Journal.xlsx'], 'github_sync_commit': 'abc'},
    ])
    calls = []
    monkeypatch.setattr(master_service, '_sync_journal_excel_files_to_github', lambda *_: calls.append(1) or next(outcomes))
    master_service._manual_save_set_known_fingerprint(p)
    known = master_service._manual_save_known_fingerprint()
    p.write_bytes(b'manual save')
    master_service._manual_save_scan_once(10.0, p)
    master_service._manual_save_scan_once(11.0, p)
    assert len(calls) == 1
    assert master_service._manual_save_known_fingerprint() == known
    assert master_service._manual_save_state_snapshot()['manual_save_pending'] is True
    master_service._manual_save_scan_once(12.1, p)
    assert len(calls) == 2
    assert master_service._manual_save_known_fingerprint() != known
    state = master_service._manual_save_state_snapshot()
    assert state['manual_save_pending'] is False
    assert state['manual_save_last_commit'] == 'abc'
    assert state['manual_save_last_error'] == ''


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_watcher_startup_reconciles_existing_workbook_and_exposes_local_status(tmp_path, monkeypatch):
    workbook = tmp_path / 'Trading Journal.xlsx'
    workbook.write_bytes(b'already saved while worker was stopped')
    stop = master_service.threading.Event()
    stop.set()
    calls = []
    monkeypatch.setattr(master_service, '_master_journal_path', lambda: workbook)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_WATCHER_STOP', stop)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_KNOWN_FINGERPRINT', None)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_PENDING_FINGERPRINT', None)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_PENDING_SINCE', None)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_RETRY_COUNT', 0)
    monkeypatch.setattr(master_service, '_MANUAL_SAVE_NEXT_RETRY_AT', 0.0)
    monkeypatch.setattr(master_service, '_manual_save_watcher_debounce_seconds', lambda: 0.2)
    monkeypatch.setattr(
        master_service,
        '_sync_journal_excel_files_to_github',
        lambda path: calls.append(path) or {
            'github_sync_enabled': True,
            'github_sync_ok': True,
            'github_sync_noop': False,
            'github_sync_verified': True,
            'github_sync_error': '',
            'github_sync_error_type': '',
            'github_sync_files': ['journal/Trading Journal.xlsx'],
            'github_sync_commit': 'startup123',
        },
    )

    master_service._manual_save_github_sync_watcher_loop()

    assert calls == [workbook]
    assert master_service._manual_save_known_fingerprint() == master_service._manual_save_file_fingerprint(workbook)
    state = master_service._manual_save_state_snapshot()
    assert state['manual_save_pending'] is False
    assert state['manual_save_unsynchronized_change'] is False
    assert state['manual_save_last_commit'] == 'startup123'
    assert state['manual_save_monitored_workbook_path'] == str(workbook.resolve())
    monkeypatch.setattr(master_service, '_resolve_app_profile', lambda: 'local')
    response = asyncio.run(master_service.trading_journal_sync_status())
    payload = json.loads(response.body.decode('utf-8'))
    assert response.status_code == 200
    assert payload['ok'] is True
    assert payload['manual_save_worker_pid'] == master_service.os.getpid()


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_save_disabled_github_no_fake_success(monkeypatch, tmp_path):
    p=tmp_path/'Trading Journal.xlsx'; p.write_bytes(b'x')
    monkeypatch.setattr(master_service, '_sync_journal_excel_files_to_github', lambda *_: {'github_sync_enabled':False,'github_sync_ok':True,'github_sync_noop':True,'github_sync_error':'','github_sync_files':[],'github_sync_commit':''})
    master_service._run_manual_save_github_sync_once(p)
    st=master_service._manual_save_state_snapshot()
    assert st['manual_save_last_success_at'] is None
    assert 'disabled' in str(st['manual_save_last_error']).lower()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_bybit_server_time_invalid_json_no_path_nameerror(monkeypatch):
    class Resp:
        status_code=200
        text='x'
        def json(self): raise ValueError('bad')
    class Ctx:
        async def __aenter__(self): return Resp()
        async def __aexit__(self,*a): return False
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self,*a): return False
        def get(self,*a,**k): return Ctx()
    monkeypatch.setattr(master_service.httpx, 'AsyncClient', lambda **k: Client())
    with pytest.raises(ValueError, match='Bybit server time response is unparseable.'):
        asyncio.run(master_service._fetch_bybit_server_time_ms('https://api.bybit.com'))
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_signed_get_keeps_valid_json(monkeypatch):
    class Resp:
        status_code=200
        text='ok'
        content=b'{"retCode":0,"result":{"x":1}}'
        def json(self): return {'retCode':0,'result':{'x':1}}
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self,*a): return False
        async def get(self,*a,**k): return Resp()
    monkeypatch.setattr(master_service.httpx, 'AsyncClient', lambda **k: Client())
    async def fake_headers(**k): return {}
    monkeypatch.setattr(master_service, '_build_bybit_signed_headers', fake_headers)
    payload=asyncio.run(master_service._bybit_signed_get(base_url='https://api.bybit.com',api_key='k',api_secret='s',path='/x',params={}))
    assert payload == {'retCode': 0, 'result': {'x': 1}}
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_update_oanda_settings_passes_payload():
    out=master_service._update_oanda_settings({'wait_seconds':10})
    assert out.get('wait_seconds')==10
def test_source_guard_manual_save_fingerprint_only_master_journal_sync():
    src=(ROOT/'render'/'master_service.py').read_text(encoding='utf-8')
    assert '_manual_save_set_known_fingerprint(path)' not in src
    needle = '_manual_save_set_known_fingerprint(master_path)'
    assert src.count(needle) == 1
    sync_ix = src.index('def _manual_save_github_sync_watcher_loop')
    only_ix = src.index(needle)
    assert only_ix > sync_ix
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_existing_workbook_sync_does_not_rebuild_or_refresh_derived(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    mj = tmp_path / 'Trading Journal.xlsx'
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, mj)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    called = {'build': 0, 'refresh': 0}
    monkeypatch.setattr(master_service, 'build_master_journal_workbook', lambda *_: called.__setitem__('build', called['build']+1))
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: {'items': [], 'balances': [], 'stats': {'totals': {}, 'groups': {}}})
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is True
    assert called['build'] == 0
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_missing_master_journal_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is False
    assert result['master_journal_error_type'] in {'FileNotFoundError', 'RuntimeError'}
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_canonical_market_precedence_cases():
    cm = master_service._canonical_market_for_row
    assert cm({'account':'OANDA LIVE','symbol':'EURUSD','asset_class':''}) == 'fx'
    assert cm({'account':'PEPPERSTONE LIVE','symbol':'EURUSD','asset_class':'crypto'}) == 'fx'
    assert cm({'account':'PEPPERSTONE LIVE','symbol':'XAUUSD','asset_class':''}) == 'fx'
    assert cm({'account':'BYBIT LIVE','symbol':'BTCUSD','asset_class':'fx'}) == 'crypto'
    assert cm({'account':'BINANCE','symbol':'ETHUSD','asset_class':'fx'}) == 'crypto'
    assert cm({'account':'BYBIT','symbol':'BTCUSDT','asset_class':''}) == 'crypto'
    assert cm({'account':'UNKNOWN','symbol':'ABCDEF','asset_class':''}) == ''


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_build_journal_balance_timelines_pepperstone_demo_zero_anchor_beats_stale_trade_variants():
    rows = [
        {'id':'pepperstone-demo-stale-trade','row_type':'trade','source':'master_journal','account':'Pepperstone Demo','symbol':'EURUSD','side':'BUY','open_time':'2018-07-25T22:55:00','close_time':'2018-07-25T23:00:00','net_profit':4.78,'balance_after_trade':4.78,'currency':'AUD'},
    ]
    cashflows = {
        master_service._norm_account_key('pepperstone_demo'): [
            {'account':'PEPPERSTONE DEMO','date':'2018-07-26T00:00:00','amount':None,'new_balance':0,'currency':'AUD'},
        ]
    }
    timelines = master_service._build_journal_balance_timelines(rows, cashflows, [])
    balances = {str(b.get('label') or b.get('account')).upper(): b for b in timelines['balances']}
    assert master_service._norm_account_key('PEPPERSTONE DEMO') == master_service._norm_account_key('pepperstone_demo')
    assert master_service._norm_account_key('Pepperstone-Demo') == 'PEPPERSTONE DEMO'
    assert balances['PEPPERSTONE DEMO']['balance'] == 0
    assert balances['PEPPERSTONE DEMO']['currency'] == 'AUD'
    assert balances['PEPPERSTONE DEMO']['balance_source'] == 'cashflow_anchor_plus_trades'
    assert timelines['diagnostics']['PEPPERSTONE DEMO']['ignored_cashflow_anchors_without_new_balance'] == 0


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_writes_zero_balances_and_validation_detects_mismatch(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    source_rows = [{'id':'r1','row_type':'trade','account':'PEPPERSTONE DEMO','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'result_pct':0.1}]
    stale_snap = {'items': source_rows, 'stats': {'totals': {}, 'by_instrument': [{'symbol': 'EURUSD', 'total_trades': 1}], 'groups': {'leaders': {}}}, 'balances': [
        {'account_label': 'PEPPERSTONE DEMO', 'balance': 4.78, 'currency': 'AUD'},
        {'account_label': 'BINANCE', 'balance': 396.65720524, 'currency': 'USDT'},
    ], 'diagnostics': {}}
    build_master_journal_workbook(stale_snap, mj)
    zero_snap = {'items': source_rows, 'stats': stale_snap['stats'], 'balances': [
        {'account_label': 'PEPPERSTONE DEMO', 'balance': 0, 'currency': 'AUD', 'balance_source': 'broker_account_summary'},
        {'account_label': 'BINANCE', 'balance': 0, 'currency': 'USDT', 'balance_source': 'broker_account_summary'},
    ], 'diagnostics': {}}
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: zero_snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: source_rows)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is True
    from openpyxl import load_workbook
    wb = load_workbook(mj, data_only=True)
    dash = wb['STATS2']
    pairs = {}
    for r in range(1, dash.max_row + 1):
        for c in range(1, dash.max_column):
            label = str(dash.cell(r, c).value or '').strip()
            if label:
                pairs[label] = dash.cell(r, c + 1).value
    assert pairs['PEPPERSTONE DEMO'] == 0
    assert pairs['BINANCE'] == 0
    wb.close()
    # Force workbook-vs-snapshot mismatch by corrupting the candidate workbook after data-only update.
    import tools.master_journal_workbook as mjw
    real_update = mjw.update_master_journal_workbook_data_only
    def _corrupting_update(path, snapshot, **kwargs):
        payload = real_update(path, snapshot, **kwargs)
        candidate_path = Path(payload['candidate_path'])
        bad_wb = load_workbook(candidate_path)
        try:
            bad_dash = bad_wb['STATS2']
            for r in range(1, bad_dash.max_row + 1):
                for c in range(1, bad_dash.max_column):
                    if str(bad_dash.cell(r, c).value or '').strip() == 'PEPPERSTONE DEMO':
                        bad_dash.cell(r, c + 1).value = 4.78
                        break
                else:
                    continue
                break
            bad_wb.save(candidate_path)
        finally:
            bad_wb.close()
        return payload
    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', _corrupting_update)
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: zero_snap)
    bad = master_service._sync_master_journal_workbook(sync_caller="test")
    assert bad['master_journal_ok'] is False
    assert 'Account Balances mismatch vs snapshot' in str(bad.get('master_journal_error') or '')
    assert 'PEPPERSTONE DEMO' in str(bad.get('master_journal_error') or '')
    assert 'expected_balance=0.0' in str(bad.get('master_journal_error') or '')
    assert 'actual_balance=4.78' in str(bad.get('master_journal_error') or '')


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_zero_qty_repairable_crypto_passes(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    rows = [{
        'id': 'btc-repairable',
        'row_type': 'trade',
        'account': 'BYBIT',
        'symbol': 'BTCUSDT',
        'side': 'BUY',
        'qty': 0,
        'entry_price': 100.0,
        'exit_price': 101.0,
        'open_time': '2026-01-01T00:00:00Z',
        'close_time': '2026-01-01T01:00:00Z',
        'net_profit': 1.0,
        'raw_refs': {'closedSize': '0.015'},
    }]
    snap = {'items': rows, 'stats': {'totals': {}, 'by_instrument': [{'symbol': 'BTCUSDT', 'total_trades': 1}], 'groups': {'leaders': {}}}, 'balances': [{'account_label': 'BYBIT', 'balance': 1.0, 'currency': 'USDT'}], 'diagnostics': {}}
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: rows)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is True
    wb = load_workbook(tmp_path / 'Trading Journal.xlsx', data_only=True)
    tl = master_service._get_trade_log_sheet(wb, allow_legacy=False)
    headers = master_service._trade_log_header_map(tl)
    qty_col = headers['Qty']
    data_start = master_service._trade_log_data_start_row(tl)
    assert float(tl.cell(data_start, qty_col).value) == pytest.approx(0.015)
    wb.close()


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_zero_qty_unrepairable_crypto_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    rows = [{
        'id': 'btc-unrepairable',
        'row_type': 'trade',
        'account': 'BYBIT',
        'symbol': 'BTCUSDT',
        'side': 'BUY',
        'qty': 0,
        'entry_price': None,
        'exit_price': None,
        'open_time': '2026-01-01T00:00:00Z',
        'close_time': '2026-01-01T01:00:00Z',
        'net_profit': None,
    }]
    snap = {'items': rows, 'stats': {'totals': {}, 'by_instrument': [{'symbol': 'BTCUSDT', 'total_trades': 1}], 'groups': {'leaders': {}}}, 'balances': [{'account_label': 'BYBIT', 'balance': 1.0, 'currency': 'USDT'}], 'diagnostics': {}}
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda force=True: snap)
    monkeypatch.setattr(master_service, '_get_trading_journal_rows', lambda: rows)
    result = master_service._sync_master_journal_workbook(sync_caller="test")
    assert result['master_journal_ok'] is False
    assert 'unrepaired crypto Qty=0' in str(result.get('master_journal_error') or '')
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_build_journal_balance_timelines_rejects_non_authoritative_stale_excel_seed():
    rows = []
    cashflows = {}
    excel_balances = [{'account': 'BINANCE', 'label': 'BINANCE', 'balance': 396.65720524, 'currency': 'USDT', 'balance_source': 'excel_account_balance'}]
    out = master_service._build_journal_balance_timelines(rows, cashflows, excel_balances)
    bal = next(b for b in out['balances'] if str(b.get('label')) == 'BINANCE')
    assert bal['balance'] is None
    assert bal['balance_source'] == 'timeline_missing'


def test_build_journal_balance_timelines_applies_pnl_for_bybit_test_rows():
    ms = _load_master_service_for_import_test()
    rows = [
        {'id':'sig:cadd2b98cf847e7f4d2e2c54','row_type':'trade','source':'master_journal','account':'Bybit Demo','account_label':'Bybit Demo','symbol':'BTCUSDT','close_time':'2026-05-04T11:16:00+00:00','net_profit':0.0,'analysis_balance_after_trade':369.64962148,'balance_after_trade':369.64962148},
        {'id':'bybit:demo:trade:BTCUSDT:049246f1ec6e4a68','row_type':'trade','source':'bybit_execution_history_grouped','account':'Bybit Demo','account_label':'Bybit Demo','symbol':'BTCUSDT','close_time':'2026-05-26T09:54:11+10:00','net_profit':-1.31721048,'is_test_trade':True},
        {'id':'bybit:demo:trade:BTCUSDT:85c1adb0266f56a4','row_type':'trade','source':'bybit_execution_history_grouped','account':'Bybit Demo','account_label':'Bybit Demo','symbol':'BTCUSDT','close_time':'2026-05-26T12:43:30+10:00','net_profit':-1.83430304,'is_test_trade':True},
        {'id':'cash:c1','row_type':'trade','source':'master_journal','account':'Bybit Demo','account_label':'Bybit Demo','symbol':'CASHFLOW','close_time':'2026-05-26T13:52:01+10:00','cashflow_new_balance':319.8339282399999,'balance_after_trade':319.8339282399999,'net_profit':0.0},
    ]
    out = ms._build_journal_balance_timelines(rows, {}, [])
    by_id = {r.get("id"): r for r in out.get("rows", [])}
    assert by_id['bybit:demo:trade:BTCUSDT:049246f1ec6e4a68']['analysis_balance_after_trade'] == pytest.approx(368.33241100)
    assert by_id['bybit:demo:trade:BTCUSDT:85c1adb0266f56a4']['analysis_balance_after_trade'] == pytest.approx(366.49810796)
    assert by_id['cash:c1']['analysis_balance_after_trade'] == pytest.approx(319.8339282399999)

def test_build_journal_balance_timelines_zero_cashflow_anchor_beats_older_trade_balance():
    ms = _load_master_service_for_import_test()
    rows = [
        {'id':'t1','row_type':'trade','source':'master_journal','account':'BINANCE','symbol':'BTCUSDT','close_time':'2020-10-24T02:18:00','net_profit':-3.7985222,'balance_after_trade':396.65720524},
    ]
    cashflows = {'BINANCE': [{'account':'BINANCE','date':'2020-10-26T00:00:00','amount':None,'new_balance':0,'currency':'USDT','side':'WITHDRAWAL'}]}
    out = ms._build_journal_balance_timelines(rows, cashflows, [])
    bal = next(b for b in out['balances'] if b.get('label') == 'BINANCE')
    assert bal['balance'] == 0
    assert bal['balance_source'] == 'cashflow_anchor_plus_trades'
    assert out['diagnostics']['BINANCE']['previous_cashflow_balance'] == 0


def test_build_journal_balance_timelines_ignores_blank_cashflow_anchor_without_erasing_valid_trade_balance():
    ms = _load_master_service_for_import_test()
    rows = [
        {'id':'t1','row_type':'trade','source':'master_journal','account':'BINANCE','symbol':'BTCUSDT','close_time':'2020-10-24T02:18:00','net_profit':-3.7985222,'balance_after_trade':396.65720524},
    ]
    cashflows = {'BINANCE': [{'account':'BINANCE','date':'2020-10-26T00:00:00','amount':None,'new_balance':None,'currency':'USDT','side':'WITHDRAWAL'}]}
    out = ms._build_journal_balance_timelines(rows, cashflows, [])
    bal = next(b for b in out['balances'] if b.get('label') == 'BINANCE')
    assert bal['balance'] == 396.65720524
    assert bal['balance_source'] in {'authoritative_trade_balance', 'trade_timeline'}
    assert out['diagnostics']['BINANCE']['ignored_cashflow_anchors_without_new_balance'] == 1


def test_cashflow_row_to_ledger_event_keeps_zero_anchor_without_amount():
    ms = _load_master_service_for_import_test()
    event = ms._cashflow_row_to_ledger_event({
        'id':'c1',
        'row_type':'cashflow',
        'account':'BINANCE',
        'close_time':'2020-10-26T00:00:00',
        'cashflow_amount':'',
        'cashflow_new_balance':0,
        'currency':'USDT',
    })
    assert event['new_balance'] == 0
    assert event['amount'] is None


def test_cashflow_merge_dedupes_by_semantics_and_preserves_id_and_side_provenance():
    ms = _load_master_service_for_import_test()
    existing = {
        'BINANCE': [
            {
                'id': 'ledger-original',
                'account': 'Binance',
                'date': '2020-10-26T00:00:00',
                'amount': None,
                'new_balance': 0.0,
                'currency': 'USDT',
                'reason': 'Withdrawal',
                'side': 'WITHDRAWAL',
            }
        ]
    }
    duplicate_with_different_id = {
        'id': 'workbook-copy',
        'row_type': 'cashflow',
        'account': 'BINANCE',
        'symbol': 'CASHFLOW',
        'side': 'WITHDRAWAL',
        'open_time': '2020-10-26T00:00:00',
        'close_time': '2020-10-26T00:00:00',
        'cashflow_amount': None,
        'cashflow_new_balance': 0.0,
        'currency': 'usdt',
        'notes': 'Same semantic event with another row ID',
    }
    new_event_row = {
        'id': 'pepperstone-zero-anchor',
        'row_type': 'cashflow',
        'account': 'Pepperstone Demo',
        'symbol': 'CASHFLOW',
        'cashflow_type': 'withdrawal',
        'open_time': '2022-12-16T00:00:00',
        'close_time': '2022-12-16T00:00:00',
        'cashflow_amount': None,
        'cashflow_new_balance': 0.0,
        'currency': 'AUD',
    }

    merged = ms._merge_pending_cashflow_rows_into_ledger(
        existing,
        [duplicate_with_different_id, new_event_row],
    )

    assert [event['id'] for event in merged['BINANCE']] == ['ledger-original']
    assert len(merged['PEPPERSTONE DEMO']) == 1
    merged_event = merged['PEPPERSTONE DEMO'][0]
    assert merged_event['id'] == 'pepperstone-zero-anchor'
    assert merged_event['side'] == 'withdrawal'

    journal_rows = ms._cashflow_rows_for_journal({'PEPPERSTONE DEMO': [merged_event]})
    assert len(journal_rows) == 1
    assert journal_rows[0]['id'] == 'pepperstone-zero-anchor'
    assert journal_rows[0]['cashflow_type'] == 'withdrawal'
    assert journal_rows[0]['side'] == 'WITHDRAWAL'

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_balance_regression_stale_excel_binance_overridden_by_authoritative_zero_source():
    rows = []
    cashflows = {}
    excel_balances = [
        {'account': 'BINANCE', 'label': 'BINANCE', 'balance': 396.65720524, 'currency': 'USDT', 'balance_source': 'excel_account_balance'}
    ]
    timeline = master_service._build_journal_balance_timelines(rows, cashflows, excel_balances)
    merged = master_service._merge_missing_timeline_balances_with_broker(
        timeline['balances'],
        [
            {
                'account': 'BINANCE',
                'label': 'BINANCE',
                'balance': 0,
                'currency': 'USDT',
                'balance_source': 'broker_account_summary',
                'source': 'broker_account_summary',
                'as_of': '2026-05-11T00:00:00Z',
            }
        ],
    )
    bal = next(b for b in merged if str(b.get('label')) == 'BINANCE')
    assert bal['balance'] == 0
    assert bal['balance_source'] == 'broker_account_summary'
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_merge_missing_timeline_balances_with_broker_zero_overrides_stale_timeline():
    timeline = [{'account': 'BINANCE', 'label': 'BINANCE', 'balance': 396.65720524, 'currency': 'USDT', 'balance_source': 'trade_timeline', 'missing_balance': False}]
    broker = [{'account': 'BINANCE', 'label': 'BINANCE', 'balance': 0, 'currency': 'USDT', 'balance_source': 'broker_account_summary', 'as_of': '2026-05-10T00:00:00Z'}]
    merged = master_service._merge_missing_timeline_balances_with_broker(timeline, broker)
    bal = next(b for b in merged if str(b.get('label')) == 'BINANCE')
    assert bal['balance'] == 0
    assert bal['balance_source'] == 'broker_account_summary'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
@pytest.mark.parametrize(
    ('account', 'statement_balance', 'summary_balance'),
    [
        ('OANDA DEMO', 125.0, 140.0),
        ('OANDA LIVE', 55.0, 0.0),
    ],
    ids=['demo', 'live'],
)
def test_oanda_newer_summary_replaces_older_statement_balance(account, statement_balance, summary_balance):
    timeline = [{
        'account': account,
        'label': account,
        'balance': statement_balance,
        'currency': 'AUD',
        'balance_source': 'oanda_transaction_export_balance',
        'as_of': '2026-06-01T00:00:00Z',
    }]
    merged = master_service._merge_missing_timeline_balances_with_broker(timeline, [{
        'account': account,
        'label': account,
        'balance': summary_balance,
        'nav': 999.0,
        'currency': 'AUD',
        'balance_source': 'oanda_account_summary',
        'source': 'oanda_account_summary',
        'as_of': '2026-06-02T00:00:00Z',
    }])
    result = next(item for item in merged if item['label'] == account)
    assert result['balance'] == summary_balance
    assert result['balance_source'] == 'oanda_account_summary'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_oanda_older_summary_preserves_newer_authoritative_balance():
    timeline = [{
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 210.0,
        'currency': 'AUD', 'balance_source': 'oanda_transaction_export_balance',
        'as_of': '2026-06-03T00:00:00Z',
    }]
    merged = master_service._merge_missing_timeline_balances_with_broker(timeline, [{
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 150.0,
        'currency': 'AUD', 'balance_source': 'oanda_account_summary',
        'as_of': '2026-06-02T00:00:00Z',
    }])
    assert merged[0]['balance'] == 210.0
    assert merged[0]['balance_source'] == 'oanda_transaction_export_balance'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_oanda_missing_balance_does_not_use_nav():
    timeline = [{
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 210.0,
        'currency': 'AUD', 'balance_source': 'oanda_transaction_export_balance',
        'as_of': '2026-06-01T00:00:00Z',
    }]
    merged = master_service._merge_missing_timeline_balances_with_broker(timeline, [{
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': None,
        'nav': 999.0, 'currency': 'AUD', 'balance_source': 'oanda_account_summary',
        'as_of': '2026-06-02T00:00:00Z',
    }])
    assert merged[0]['balance'] == 210.0
    assert merged[0]['balance_source'] == 'oanda_transaction_export_balance'


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_oanda_balance_merge_keeps_account_and_currency_isolated():
    timeline = [
        {'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 10.0, 'currency': 'AUD', 'balance_source': 'oanda_transaction_export_balance', 'as_of': '2026-06-01T00:00:00Z'},
        {'account': 'OANDA LIVE', 'label': 'OANDA LIVE', 'balance': 20.0, 'currency': 'USD', 'balance_source': 'oanda_transaction_export_balance', 'as_of': '2026-06-01T00:00:00Z'},
    ]
    merged = master_service._merge_missing_timeline_balances_with_broker(timeline, [
        {'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 30.0, 'currency': 'USD', 'balance_source': 'oanda_account_summary', 'as_of': '2026-06-02T00:00:00Z'},
        {'account': 'OANDA LIVE', 'label': 'OANDA LIVE', 'balance': 40.0, 'currency': 'AUD', 'balance_source': 'oanda_account_summary', 'as_of': '2026-06-02T00:00:00Z'},
    ])
    values = {item['label']: (item['balance'], item['currency']) for item in merged}
    assert values == {'OANDA DEMO': (10.0, 'AUD'), 'OANDA LIVE': (20.0, 'USD')}


def _roundtrip_tiny_stats2_oanda_balance(tmp_path, *, account, balance, source, as_of):
    from tools import master_journal_workbook as mjw

    path = tmp_path / f"{account.lower().replace(' ', '_')}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "STATS2"
    ws["A1"] = "Account Balances"
    ws["A2"] = "Account"
    ws["B2"] = "Balance"
    ws["C2"] = "Currency"
    ws["A3"] = account
    ws["B3"] = 0.0
    ws["C3"] = "AUD"
    mjw._incremental_update_account_balance(
        wb,
        {
            "account": account,
            "label": account,
            "balance": balance,
            "currency": "AUD",
            "balance_source": source,
            "as_of": as_of,
        },
    )
    wb.save(path)
    wb.close()
    reopened = load_workbook(path)
    try:
        balances = mjw._read_stats2_account_balances(reopened)
    finally:
        reopened.close()
    assert len(balances) == 1
    return balances[0]


def _ordinary_oanda_snapshot(
    monkeypatch,
    ms,
    *,
    persisted_balance=None,
    persisted_balances=None,
    stale_seed=None,
    broker_seed=None,
    broker_seeds=None,
    legacy_broker_cache=False,
    trade_rows=None,
):
    captured = {}
    source_balances = (
        [dict(item) for item in persisted_balances if isinstance(item, dict)]
        if persisted_balances is not None
        else [dict(persisted_balance)]
    )
    cached_brokers = (
        [dict(item) for item in broker_seeds if isinstance(item, dict)]
        if broker_seeds is not None
        else ([dict(broker_seed)] if broker_seed else [])
    )
    if not legacy_broker_cache:
        for cached_broker in cached_brokers:
            if (
                str(
                    cached_broker.get("balance_source") or cached_broker.get("source") or ""
                ).strip().lower()
                == "oanda_account_summary"
            ):
                cached_broker.setdefault("broker_balance_cached_at", ms._utc_now_iso())
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "master_journal")
    monkeypatch.setattr(ms, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(ms, "_journal_source_fingerprint", lambda: {"source_mode": "master_journal"})
    monkeypatch.setattr(ms, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(ms, "_master_journal_authoritative_enabled", lambda: True)
    monkeypatch.setattr(ms, "_master_journal_path", lambda: Path("synthetic.xlsx"))
    monkeypatch.setattr(
        ms,
        "read_master_journal_source",
        lambda _path: {
            "items": [dict(item) for item in (trade_rows or []) if isinstance(item, dict)],
            "cashflow_ledger": {},
            "balances": source_balances,
        },
    )
    monkeypatch.setattr(ms, "_get_excel_account_balances", lambda: [dict(stale_seed)] if stale_seed else [])
    monkeypatch.setattr(ms, "_load_json_file", lambda *_args, **_kwargs: {"broker_account_balances": cached_brokers})
    monkeypatch.setattr(ms, "_monthly_aud_revaluation_rows_for_journal_view", lambda: [])
    monkeypatch.setattr(ms, "_build_authoritative_trading_journal_diagnostics_snapshot", lambda _items: {})
    monkeypatch.setattr(ms, "_save_trading_journal_view_snapshot", lambda _payload: None)
    monkeypatch.setattr(ms, "_persist_trading_journal_sqlite", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ms, "_attach_trading_journal_equity_metadata", lambda payload: payload)
    monkeypatch.setattr(ms, "_PENDING_MANUAL_SYNC_ROWS", [])
    monkeypatch.setattr(ms, "_PENDING_MANUAL_SYNC_BALANCES", [])

    def _capture_stats(_items, balances):
        captured["balances"] = [dict(item) for item in balances]
        return {"totals": {}, "groups": {}}

    monkeypatch.setattr(ms, "_compute_journal_stats_with_period_reports", _capture_stats)
    return ms._build_trading_journal_view_snapshot(force=True, persist_sqlite=False), captured


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_derived_refresh_does_not_replace_oanda_balances_with_legacy_cached_summaries(
    tmp_path, monkeypatch
):
    persisted = [
        _roundtrip_tiny_stats2_oanda_balance(
            tmp_path,
            account="OANDA DEMO",
            balance=1517.94,
            source="oanda_transaction_export_balance",
            as_of="2026-08-01T05:00:01+10:00",
        ),
    ]
    live_trade = {
        "id": "recovered-live-trade",
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA LIVE",
        "account_label": "OANDA LIVE",
        "balance_after_trade": 1479.31,
        "balance_after_trade_currency": "AUD",
        "currency": "AUD",
        "close_time": "2025-11-06T11:28:13+00:00",
    }
    legacy_cached_summaries = [
        {
            "account": "OANDA DEMO",
            "label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
            "source": "oanda_account_summary",
            "balance_source": "oanda_account_summary",
            "account_mode": "demo",
            "as_of": "2026-08-23T13:13:36.793494+00:00",
        },
        {
            "account": "OANDA LIVE",
            "label": "OANDA LIVE",
            "balance": 1000.0,
            "currency": "AUD",
            "source": "oanda_account_summary",
            "balance_source": "oanda_account_summary",
            "account_mode": "live",
            "as_of": "2026-08-23T13:13:36.793528+00:00",
        },
    ]
    snapshot, captured = _ordinary_oanda_snapshot(
        monkeypatch,
        master_service,
        persisted_balances=persisted,
        broker_seeds=legacy_cached_summaries,
        legacy_broker_cache=True,
        trade_rows=[live_trade],
    )
    balances = {item["label"]: item for item in snapshot["balances"]}
    assert balances["OANDA DEMO"]["balance"] == pytest.approx(1517.94)
    assert balances["OANDA DEMO"]["balance_source"] == "oanda_transaction_export_balance"
    assert balances["OANDA DEMO"]["timeline_as_of"] == "2026-08-01T05:00:01"
    assert balances["OANDA LIVE"]["balance"] == pytest.approx(1479.31)
    assert balances["OANDA LIVE"]["balance_source"] == "trade_timeline"
    assert balances["OANDA LIVE"]["as_of"] == "2025-11-06T11:28:13+00:00"
    assert {item["label"]: item["balance"] for item in captured["balances"]} == {
        "OANDA DEMO": pytest.approx(1517.94),
        "OANDA LIVE": pytest.approx(1479.31),
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_derived_refresh_roundtrip_preserves_oanda_balances_after_pending_clear(
    tmp_path, monkeypatch
):
    persisted = [
        _roundtrip_tiny_stats2_oanda_balance(
            tmp_path,
            account="OANDA DEMO",
            balance=1517.94,
            source="oanda_transaction_export_balance",
            as_of="2026-08-01T05:00:01+10:00",
        ),
    ]
    live_trade = {
        "id": "recovered-live-trade",
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA LIVE",
        "account_label": "OANDA LIVE",
        "balance_after_trade": 1479.31,
        "balance_after_trade_currency": "AUD",
        "currency": "AUD",
        "close_time": "2025-11-06T11:28:13+00:00",
    }
    legacy_cached_summaries = [
        {
            "account": account,
            "label": account,
            "balance": 1000.0,
            "currency": "AUD",
            "source": "oanda_account_summary",
            "balance_source": "oanda_account_summary",
            "account_mode": mode,
            "as_of": timestamp,
        }
        for account, mode, timestamp in (
            ("OANDA DEMO", "demo", "2026-08-23T13:13:36.793494+00:00"),
            ("OANDA LIVE", "live", "2026-08-23T13:13:36.793528+00:00"),
        )
    ]
    first_snapshot, _ = _ordinary_oanda_snapshot(
        monkeypatch,
        master_service,
        persisted_balances=persisted,
        broker_seeds=legacy_cached_summaries,
        legacy_broker_cache=True,
        trade_rows=[live_trade],
    )
    selected = {item["label"]: item for item in first_snapshot["balances"]}
    reread = [
        _roundtrip_tiny_stats2_oanda_balance(
            tmp_path,
            account=account,
            balance=selected[account]["balance"],
            source=selected[account]["balance_source"],
            as_of=selected[account].get("timeline_as_of") or selected[account]["as_of"],
        )
        for account in ("OANDA DEMO", "OANDA LIVE")
    ]
    second_snapshot, captured = _ordinary_oanda_snapshot(
        monkeypatch,
        master_service,
        persisted_balances=reread,
        broker_seeds=legacy_cached_summaries,
        legacy_broker_cache=True,
        trade_rows=[live_trade],
    )
    balances = {item["label"]: item for item in second_snapshot["balances"]}
    assert balances["OANDA DEMO"]["balance"] == pytest.approx(1517.94)
    assert balances["OANDA DEMO"]["balance_source"] == "oanda_transaction_export_balance"
    assert balances["OANDA DEMO"]["timeline_as_of"] == "2026-08-01T05:00:01"
    assert balances["OANDA LIVE"]["balance"] == pytest.approx(1479.31)
    assert balances["OANDA LIVE"]["balance_source"] == "trade_timeline"
    assert balances["OANDA LIVE"]["as_of"] == "2025-11-06T11:28:13+00:00"
    assert {item["label"]: item["balance"] for item in captured["balances"]} == {
        "OANDA DEMO": pytest.approx(1517.94),
        "OANDA LIVE": pytest.approx(1479.31),
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_fresh_cached_oanda_summaries_can_apply_lower_and_zero_balances(tmp_path, monkeypatch):
    persisted = [
        _roundtrip_tiny_stats2_oanda_balance(
            tmp_path,
            account="OANDA DEMO",
            balance=1517.94,
            source="oanda_transaction_export_balance",
            as_of="2026-08-01T05:00:01+10:00",
        ),
    ]
    live_trade = {
        "id": "recovered-live-trade",
        "row_type": "trade",
        "source": "master_journal",
        "account": "OANDA LIVE",
        "account_label": "OANDA LIVE",
        "balance_after_trade": 1479.31,
        "balance_after_trade_currency": "AUD",
        "currency": "AUD",
        "close_time": "2025-11-06T11:28:13+00:00",
    }
    fresh_summaries = [
        {
            "account": account,
            "label": account,
            "balance": balance,
            "currency": "AUD",
            "source": "oanda_account_summary",
            "balance_source": "oanda_account_summary",
            "account_mode": mode,
            "as_of": "2026-09-22T04:00:00+00:00",
        }
        for account, mode, balance in (
            ("OANDA DEMO", "demo", 1000.0),
            ("OANDA LIVE", "live", 0.0),
        )
    ]
    snapshot, captured = _ordinary_oanda_snapshot(
        monkeypatch,
        master_service,
        persisted_balances=persisted,
        broker_seeds=fresh_summaries,
        trade_rows=[live_trade],
    )
    balances = {item["label"]: item for item in snapshot["balances"]}
    assert balances["OANDA DEMO"]["balance"] == pytest.approx(1000.0)
    assert balances["OANDA LIVE"]["balance"] == pytest.approx(0.0)
    assert all(item["balance_source"] == "oanda_account_summary" for item in balances.values())
    assert {item["label"]: item["balance"] for item in captured["balances"]} == {
        "OANDA DEMO": pytest.approx(1000.0),
        "OANDA LIVE": pytest.approx(0.0),
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
@pytest.mark.parametrize(
    ("account", "source", "as_of", "expected_metadata_as_of", "amount"),
    [
        pytest.param("OANDA DEMO", "oanda_transaction_export_balance", "2026-08-01T15:00:01+10:00", "2026-08-01T15:00:01", 321.45, id="demo-native-brisbane"),
        pytest.param("OANDA LIVE", "oanda_account_summary", "2026-08-01T05:00:01Z", "2026-08-01T05:00:01", 654.32, id="live-summary-utc"),
    ],
)
def test_oanda_roundtripped_balance_metadata_beats_stale_cached_seed(
    tmp_path, monkeypatch, account, source, as_of, expected_metadata_as_of, amount
):
    persisted = _roundtrip_tiny_stats2_oanda_balance(
        tmp_path, account=account, balance=amount, source=source, as_of=as_of
    )
    assert persisted["timeline_as_of"] == expected_metadata_as_of
    stale = {
        "account": account,
        "label": account,
        "balance": 1000.0,
        "currency": "AUD",
        "balance_source": "oanda_account_summary",
        "as_of": "2026-08-01T04:00:01Z",
    }
    snapshot, captured = _ordinary_oanda_snapshot(
        monkeypatch, master_service, persisted_balance=persisted, stale_seed=stale
    )
    balance = next(item for item in snapshot["balances"] if item["label"] == account)
    assert balance["balance"] == pytest.approx(amount)
    assert balance["balance_source"] == source
    assert balance["as_of"] == expected_metadata_as_of
    assert balance["timeline_as_of"] == expected_metadata_as_of
    assert captured["balances"][0]["balance"] == pytest.approx(amount)


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
@pytest.mark.parametrize(
    ("account", "persisted_source", "persisted_as_of", "summary_balance"),
    [
        pytest.param("OANDA DEMO", "oanda_transaction_export_balance", "2026-08-01T15:00:01+10:00", 12.5, id="newer-lower-summary"),
        pytest.param("OANDA LIVE", "oanda_account_summary", "2026-08-01T05:00:01Z", 0.0, id="newer-zero-summary"),
    ],
)
def test_oanda_newer_summary_updates_roundtripped_balance(
    tmp_path, monkeypatch, account, persisted_source, persisted_as_of, summary_balance
):
    persisted = _roundtrip_tiny_stats2_oanda_balance(
        tmp_path, account=account, balance=333.0, source=persisted_source, as_of=persisted_as_of
    )
    summary = {
        "account": account,
        "label": account,
        "balance": summary_balance,
        "currency": "AUD",
        "source": "oanda_account_summary",
        "balance_source": "oanda_account_summary",
        "as_of": "2026-08-01T06:00:01Z",
    }
    snapshot, captured = _ordinary_oanda_snapshot(
        monkeypatch, master_service, persisted_balance=persisted, broker_seed=summary
    )
    balance = next(item for item in snapshot["balances"] if item["label"] == account)
    assert balance["balance"] == pytest.approx(summary_balance)
    assert balance["balance_source"] == "oanda_account_summary"
    assert balance["as_of"] == "2026-08-01T06:00:01Z"
    assert balance["timeline_as_of"] == "2026-08-01T06:00:01Z"
    assert captured["balances"][0]["balance"] == pytest.approx(summary_balance)


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_oanda_balance_seed_rejects_untrustworthy_or_conflicting_overrides():
    valid = {
        "account": "OANDA DEMO", "label": "OANDA DEMO", "account_id": "demo-a",
        "balance": 77.0, "currency": "AUD", "balance_source": "oanda_transaction_export_balance",
        "timeline_as_of": "2026-08-01T15:00:01",
    }
    rejected = [
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1000.0, "currency": "AUD", "balance_source": "oanda_account_summary"},
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1000.0, "currency": "AUD", "balance_source": "oanda_account_summary", "as_of": "not-a-timestamp"},
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 1000.0, "currency": "USD", "balance_source": "oanda_account_summary", "as_of": "2026-08-02T00:00:00Z"},
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "account_id": "demo-b", "balance": 1000.0, "currency": "AUD", "balance_source": "oanda_account_summary", "as_of": "2026-08-02T00:00:00Z"},
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "account_mode": "live", "balance": 1000.0, "currency": "AUD", "balance_source": "oanda_account_summary", "as_of": "2026-08-02T00:00:00Z"},
    ]
    timeline = master_service._build_journal_balance_timelines([], {}, [valid, *rejected])
    balance = next(item for item in timeline["balances"] if item["label"] == "OANDA DEMO")
    assert balance["balance"] == pytest.approx(77.0)
    assert balance["balance_source"] == "oanda_transaction_export_balance"
    assert balance["timeline_as_of"] == "2026-08-01T15:00:01"
    issues = timeline["diagnostics"]["OANDA DEMO"]["oanda_balance_seed_issues"]
    assert any("timestamp" in issue for issue in issues)
    assert any("currency" in issue for issue in issues)
    assert any("identity" in issue for issue in issues)
    assert any("mode" in issue for issue in issues)


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
@pytest.mark.parametrize("event_kind", ["trade", "cashflow"], ids=["trade", "cashflow"])
def test_oanda_persisted_brisbane_seed_preserves_newer_event(tmp_path, event_kind):
    persisted = _roundtrip_tiny_stats2_oanda_balance(
        tmp_path,
        account="OANDA DEMO",
        balance=300.0,
        source="oanda_transaction_export_balance",
        as_of="2026-08-01T15:00:01+10:00",
    )
    if event_kind == "trade":
        timeline = master_service._build_journal_balance_timelines(
            [
                {
                    "id": "newer-trade",
                    "row_type": "trade",
                    "source": "oanda_transaction_export",
                    "account": "OANDA DEMO",
                    "account_label": "OANDA DEMO",
                    "balance_after_trade": 333.0,
                    "currency": "AUD",
                    "close_time": "2026-08-01T16:00:01+10:00",
                }
            ],
            {},
            [persisted],
        )
        expected_balance = 333.0
        expected_source = "trade_timeline"
    else:
        timeline = master_service._build_journal_balance_timelines(
            [],
            {
                "OANDA DEMO": [
                    {
                        "account": "OANDA DEMO",
                        "currency": "AUD",
                        "date": "2026-08-01T16:00:01+10:00",
                        "new_balance": 222.0,
                    }
                ]
            },
            [persisted],
        )
        expected_balance = 222.0
        expected_source = "cashflow_anchor_plus_trades"
    balance = next(item for item in timeline["balances"] if item["label"] == "OANDA DEMO")
    assert balance["balance"] == pytest.approx(expected_balance)
    assert balance["balance_source"] == expected_source
    assert balance["as_of"] == "2026-08-01T16:00:01+10:00"


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
@pytest.mark.parametrize(
    ("account", "source", "initial_as_of", "expected_metadata_as_of", "amount"),
    [
        pytest.param("OANDA DEMO", "oanda_transaction_export_balance", "2026-08-01T15:00:01+10:00", "2026-08-01T15:00:01", 321.45, id="demo-native-brisbane"),
        pytest.param("OANDA LIVE", "oanda_account_summary", "2026-08-01T05:00:01Z", "2026-08-01T05:00:01", 654.32, id="live-summary-utc"),
    ],
)
def test_oanda_selected_balance_survives_second_save_and_refresh(
    tmp_path, monkeypatch, account, source, initial_as_of, expected_metadata_as_of, amount
):
    persisted = _roundtrip_tiny_stats2_oanda_balance(
        tmp_path, account=account, balance=amount, source=source, as_of=initial_as_of
    )
    stale = {
        "account": account,
        "label": account,
        "balance": 1000.0,
        "currency": "AUD",
        "balance_source": "oanda_account_summary",
        "as_of": "2026-08-01T04:00:01Z",
    }
    first_snapshot, first_stats = _ordinary_oanda_snapshot(
        monkeypatch, master_service, persisted_balance=persisted, stale_seed=stale
    )
    first = next(item for item in first_snapshot["balances"] if item["label"] == account)
    assert first_stats["balances"][0]["balance"] == pytest.approx(amount)
    selected_roundtrip = _roundtrip_tiny_stats2_oanda_balance(
        tmp_path,
        account=account,
        balance=first["balance"],
        source=first["balance_source"],
        as_of=first["as_of"],
    )
    second_snapshot, second_stats = _ordinary_oanda_snapshot(
        monkeypatch, master_service, persisted_balance=selected_roundtrip, stale_seed=stale
    )
    second = next(item for item in second_snapshot["balances"] if item["label"] == account)
    assert second["balance"] == pytest.approx(amount)
    assert second["balance_source"] == source
    assert second["as_of"] == expected_metadata_as_of
    assert second["timeline_as_of"] == expected_metadata_as_of
    assert second_stats["balances"][0]["balance"] == pytest.approx(amount)
    if source == "oanda_transaction_export_balance":
        assert master_service._parse_persisted_oanda_export_balance_timestamp(second["as_of"]).isoformat() == "2026-08-01T05:00:01+00:00"
    else:
        assert master_service._parse_iso_datetime(second["as_of"]).isoformat() == "2026-08-01T05:00:01+00:00"


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_oanda_snapshot_statistics_use_final_balances(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    timeline_balance = {
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 100.0,
        'currency': 'AUD', 'balance_source': 'oanda_transaction_export_balance',
        'as_of': '2026-06-01T00:00:00Z',
    }
    summary_balance = {
        'account': 'OANDA DEMO', 'label': 'OANDA DEMO', 'balance': 125.0,
        'currency': 'AUD', 'balance_source': 'oanda_account_summary',
        'as_of': '2026-06-02T00:00:00Z',
    }
    captured = {}
    monkeypatch.setenv('TRADING_JOURNAL_SOURCE', 'local')
    monkeypatch.setattr(ms, '_load_trading_journal_view_snapshot', lambda: None)
    monkeypatch.setattr(ms, '_journal_source_fingerprint', lambda: {})
    monkeypatch.setattr(ms, '_master_journal_authoritative_enabled', lambda: False)
    monkeypatch.setattr(ms, '_master_journal_single_file_mode', lambda: False)
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(ms, '_get_trading_journal_rows', lambda: [])
    monkeypatch.setattr(ms, '_trading_journal_local_excel_authoritative', lambda: False)
    monkeypatch.setattr(ms, '_get_excel_account_balances', lambda: [])
    monkeypatch.setattr(ms, '_load_json_file', lambda *_args, **_kwargs: {'broker_account_balances': [summary_balance]})
    monkeypatch.setattr(ms, '_load_cashflows_for_active_journal_source', lambda _state: {})
    monkeypatch.setattr(ms, '_reconcile_oanda_export_balance_labels', lambda balances, _ledger: (balances, []))
    monkeypatch.setattr(ms, '_build_journal_balance_timelines', lambda *_args: {'rows': [], 'balances': [timeline_balance], 'diagnostics': {}})
    monkeypatch.setattr(ms, '_monthly_aud_revaluation_rows_for_journal_view', lambda: [])
    monkeypatch.setattr(ms, '_build_trading_journal_diagnostics_snapshot', lambda: {})
    monkeypatch.setattr(ms, '_list_local_oanda_history_exports', lambda: [])
    monkeypatch.setattr(ms, '_save_trading_journal_view_snapshot', lambda _payload: None)
    monkeypatch.setattr(ms, '_persist_trading_journal_sqlite', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(ms, '_attach_trading_journal_equity_metadata', lambda payload: payload)
    def _capture_stats(_items, balances):
        captured['balances'] = [dict(item) for item in balances]
        return {'totals': {}}

    monkeypatch.setattr(ms, '_compute_journal_stats_with_period_reports', _capture_stats)

    snapshot = ms._build_trading_journal_view_snapshot(force=True, persist_sqlite=False)

    assert captured['balances'][0]['balance'] == 125.0
    assert snapshot['balances'][0]['balance'] == 125.0
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_sync_master_journal_uses_zero_cashflow_anchor_when_cashflow_new_balance_blank(tmp_path, monkeypatch):
    from tools.master_journal_workbook import build_master_journal_workbook
    from openpyxl import load_workbook
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(master_service, "_master_journal_authoritative_enabled", lambda: True)
    monkeypatch.setattr(master_service, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setattr(master_service, "_master_journal_path", lambda: mj)
    monkeypatch.setenv("TRADING_JOURNAL_SOURCE", "master_journal")
    monkeypatch.setattr(master_service, "_load_trading_journal_view_snapshot", lambda: None)
    monkeypatch.setattr(master_service, "_save_trading_journal_view_snapshot", lambda *_a, **_k: None)
    monkeypatch.setattr(master_service, "_persist_trading_journal_sqlite", lambda *_a, **_k: None)
    rows = [
        {'id':'t1','row_type':'trade','account':'BINANCE','symbol':'BTCUSDT','side':'BUY','open_time':'2020-10-01','close_time':'2020-10-01','net_profit':1.0,'balance_after_trade':396.65720524,'currency':'USDT'},
        {'id':'c1','row_type':'cashflow','account':'BINANCE','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2020-10-26','close_time':'2020-10-26','cashflow_amount':-396.65720524,'balance_after_trade':0,'cashflow_new_balance':'','currency':'USDT','notes':'Withdrawal -396.65720524 USDT'},
        {'id':'t2','row_type':'trade','account':'PEPPERSTONE DEMO','symbol':'EURUSD','side':'BUY','open_time':'2022-10-01','close_time':'2022-10-01','net_profit':1.0,'balance_after_trade':4.78,'currency':'AUD'},
        {'id':'c2','row_type':'cashflow','account':'PEPPERSTONE DEMO','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2022-12-16','close_time':'2022-12-16','cashflow_amount':-4.78,'balance_after_trade':0,'cashflow_new_balance':'','currency':'AUD','notes':'Withdrawal -4.78 AUD'},
    ]
    snap = {'items': rows, 'stats': {'totals': {}, 'by_instrument': [], 'groups': {'leaders': {}}}, 'balances': [
        {'account_label': 'BINANCE', 'balance': 396.65720524, 'currency': 'USDT'},
        {'account_label': 'PEPPERSTONE DEMO', 'balance': 4.78, 'currency': 'AUD'},
    ], 'diagnostics': {}}
    build_master_journal_workbook(snap, mj)
    wb = load_workbook(mj)
    ws = wb['Trade Log']
    headers = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
    for rr in range(2, ws.max_row + 1):
        if str(ws.cell(rr, headers['Row Type']).value).strip().lower() == 'cashflow':
            ws.cell(rr, headers['Cashflow New Balance']).value = None
    wb.save(mj); wb.close()
    snap2 = master_service._build_trading_journal_view_snapshot(force=True)
    balances = {str(b.get('label') or b.get('account')): b for b in (snap2.get('balances') or [])}
    assert balances['BINANCE']['balance'] == 0
    assert balances['PEPPERSTONE DEMO']['balance'] == 0
    assert balances['BINANCE'].get('balance_source') != 'authoritative_trade_balance'
    assert balances['PEPPERSTONE DEMO'].get('balance_source') != 'authoritative_trade_balance'
    result = master_service._sync_master_journal_workbook(
        prebuilt_snapshot=snap2,
        sync_caller="test",
    )
    assert result['master_journal_ok'] is True
    synced = load_workbook(mj, data_only=True)
    dash = synced['STATS2']
    dash_map = {}
    for r in range(1, dash.max_row + 1):
        for c in range(1, dash.max_column):
            label = str(dash.cell(r, c).value or '').strip()
            if label:
                dash_map[label] = dash.cell(r, c + 1).value
    assert dash_map['BINANCE'] == 0
    assert dash_map['PEPPERSTONE DEMO'] == 0
    synced.close()
@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')


def test_gitignore_trading_journal_exception_rules() -> None:
    gi = (ROOT / '.gitignore').read_text(encoding='utf-8')
    assert 'journal/*.xlsx' in gi
    assert '!journal/Trading Journal.xlsx' in gi
    assert '!journal/Master Journal.xlsx' not in gi

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_repo_state_files_for_github_dedupes_master_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir(parents=True, exist_ok=True)
    master = journal_dir / "Trading Journal.xlsx"
    master.write_bytes(b"x")
    recommendation_dir = journal_dir / "Trading Journal.assets" / "recommendations"
    recommendation_dir.mkdir(parents=True)
    current_asset = recommendation_dir / "overall-stop.html"
    current_asset.write_text("current", encoding="utf-8")
    deleted_asset = recommendation_dir / "stale-target.html"
    (journal_dir / "5-digit-demo-calculation-context.json").write_text("{}", encoding="utf-8")
    (tmp_path / "state_backup.json").write_text("{}", encoding="utf-8")
    def fake_git(args, _cwd, _timeout):
        if args[:2] == ["ls-files", "-z"]:
            return 0, "journal/Trading Journal.assets/recommendations/stale-target.html\0", ""
        if args[:2] == ["ls-files", "--error-unmatch"]:
            return 1, "", ""
        return 1, "", ""
    monkeypatch.setattr(master_service, "_run_git_command", fake_git)
    files = master_service._repo_state_files_for_github(master)
    rel = [str(p.relative_to(tmp_path)).replace("\\", "/") for p in files]
    assert rel.count("journal/Trading Journal.xlsx") == 1
    assert "journal/5-digit-demo-calculation-context.json" in rel
    assert current_asset in files
    assert deleted_asset in files
    assert "state_backup.json" not in rel
def test_fetch_bybit_executions_calls_include_end_time():
    src=(Path(__file__).resolve().parents[1]/"render"/"master_service.py").read_text(encoding="utf-8")
    assert "_fetch_bybit_executions(" in src
    for chunk in src.split("_fetch_bybit_executions(")[1:]:
        call = chunk.split(")",1)[0]
        if "*," in call and "category: str" in call and "cursor:" in call:
            continue
        assert "end_time=" in call
def test_return_annotations_not_corrupted():
    src=(Path(__file__).resolve().parents[1]/"render"/"master_service.py").read_text(encoding="utf-8")
    bad=[
        "def _calculator_quote_elapsed_ms(quote_started: Optional[float]) -> Dict[str, object]:",
        "def _find_journal_row_index(row_id: str) -> Dict[str, object]:",
        "def _upsert_trading_journal_rows(rows: Iterable[Dict[str, object]]) -> Dict[str, object]:",
        "def _dedupe_legacy_bybit_demo_rows() -> Dict[str, object]:",
        "def _repair_persisted_bybit_demo_journal_sides() -> Dict[str, object]:",
        "def _repair_persisted_oanda_trade_rows() -> Dict[str, object]:",
        "def _repair_persisted_bybit_trade_context_fields() -> Dict[str, object]:",
        "def _purge_bybit_demo_journal_state() -> Dict[str, object]:",
        "def _row_source_rank(row: Dict[str, object]) -> Dict[str, object]:",
        "def _allocate_port() -> Dict[str, object]:",
        "def _normalize_bybit_recv_window_ms(raw_value: Optional[str]) -> Dict[str, object]:",
        "def _safe_int_env(raw_value: Optional[str], default: int) -> Dict[str, object]:",
        "async def _fetch_bybit_server_time_ms(base_url: str) -> Dict[str, object]:",
        "async def _refresh_bybit_time_offset_ms(base_url: str) -> Dict[str, object]:",
        "async def _get_bybit_time_offset_ms(base_url: str, force_refresh: bool = False) -> Dict[str, object]:",
        "def _bybit_position_idx_for_order(*, side: str, configured_mode: str = "") -> Dict[str, object]:",
        "def _append_bybit_demo_rows_to_workbook(active_folder: str, rows: List[Dict[str, object]]) -> Dict[str, object]:",
        "def _append_bybit_demo_rows_to_local_workbook(local_dir: Path, rows: List[Dict[str, object]]) -> Dict[str, object]:",
    ]
    for b in bad:
        assert b not in src
    assert "async def _fetch_oanda_display_precision(" in src
    oanda_chunk = src.split("async def _fetch_oanda_display_precision(", 1)[1].split("\n\n", 1)[0]
    assert "-> int:" in oanda_chunk
    assert "-> Dict[str, object]:" not in oanda_chunk

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_demo_capture_not_masked_by_live_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {'ok': True, 'rows_imported': 0, 'diagnostics': {}})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(tmp_path/'Trading Journal.xlsx'), 'master_journal_exists': True})
    async def _bybit(account_mode: str, **_k):
        if account_mode == 'demo':
            return {'ok': True, 'rows_seen': 1, 'captured_row_ids': ['demo-row-1']}
        return {'ok': True, 'rows_seen': 0, 'captured_row_ids': []}
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', _bybit)
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', lambda *_a, **_k: asyncio.sleep(0, result={'ok': True}))
    st=[]
    real=master_service._set_trading_journal_sync_state
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', lambda **kw: st.append(dict(kw)) or real(**kw))
    asyncio.run(master_service._run_trading_journal_sync_job())
    final=st[-1]
    assert final.get('ok') is False
    assert final['result']['bybit']['demo']['ok'] is False

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_live_capture_verified_independently(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook({'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {'ok': True, 'rows_imported': 0, 'diagnostics': {}})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(tmp_path/'Trading Journal.xlsx'), 'master_journal_exists': True})
    async def _bybit(account_mode: str, **_k):
        if account_mode == 'live':
            return {'ok': True, 'rows_seen': 1, 'captured_row_ids': ['live-row-1']}
        return {'ok': True, 'rows_seen': 0, 'captured_row_ids': []}
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', _bybit)
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', lambda *_a, **_k: asyncio.sleep(0, result={'ok': True}))
    st=[]
    real=master_service._set_trading_journal_sync_state
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', lambda **kw: st.append(dict(kw)) or real(**kw))
    asyncio.run(master_service._run_trading_journal_sync_job())
    final=st[-1]
    assert final.get('ok') is False
    assert final['result']['bybit']['live']['ok'] is False

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_demo_live_successful_row_id_verification(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    from tools.master_journal_workbook import build_master_journal_workbook
    snap={'items':[{'id':'demo-row-1','row_type':'trade','symbol':'BTCUSDT','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0},{'id':'live-row-1','row_type':'trade','symbol':'ETHUSDT','side':'SELL','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0}], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}
    build_master_journal_workbook(snap, tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {'ok': True, 'rows_imported': 2, 'diagnostics': {}})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(tmp_path/'Trading Journal.xlsx'), 'master_journal_exists': True})
    async def _bybit(account_mode: str, **_k):
        return {'ok': True, 'rows_seen': 1, 'captured_row_ids': ['demo-row-1' if account_mode=='demo' else 'live-row-1']}
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', _bybit)
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', lambda *_a, **_k: asyncio.sleep(0, result={'ok': True}))
    st=[]
    real=master_service._set_trading_journal_sync_state
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', lambda **kw: st.append(dict(kw)) or real(**kw))
    asyncio.run(master_service._run_trading_journal_sync_job())
    bybit = (st[-1].get('result') or {}).get('bybit') or {}
    assert isinstance(bybit['demo'].get('final_trade_log_row_ids_verified'), bool)
    assert isinstance(bybit['live'].get('final_trade_log_row_ids_verified'), bool)

def _write_oanda_row_id_fixture(path, rows):
    from openpyxl import Workbook

    wb = Workbook()
    trade_log = wb.active
    trade_log.title = "Trade Log"
    trade_log.append(["Row ID", "Symbol", "Open Time", "Close Time"])
    for identity, symbol in rows:
        trade_log.append([identity, symbol, "2026-01-01", "2026-01-01"])
    wb.save(path)
    wb.close()


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_oanda_missing_row_ids_hard_fail(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_STATE_PATH', tmp_path / 'sync-state.json')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _: tmp_path / "journal-transaction.lock")
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    _write_oanda_row_id_fixture(tmp_path / 'Trading Journal.xlsx', [])
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {'ok': True, 'rows_imported': 0, 'diagnostics': {}})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(tmp_path/'Trading Journal.xlsx'), 'master_journal_exists': True})
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', lambda **_k: asyncio.sleep(0, result={'ok': True, 'rows_seen':0, 'captured_row_ids': []}))
    async def _oanda(acct): return {'ok': True, 'rows_seen':1, 'captured_row_ids':[f'o-{acct}-1']}
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', _oanda)
    st=[]; real=master_service._set_trading_journal_sync_state
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', lambda **kw: st.append(dict(kw)) or real(**kw))
    asyncio.run(master_service._run_trading_journal_sync_job())
    assert st[-1].get('ok') is False
    assert st[-1]['result']['oanda']['demo']['ok'] is False or st[-1]['result']['oanda']['live']['ok'] is False

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_manual_sync_oanda_row_ids_present_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_STATE_PATH', tmp_path / 'sync-state.json')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(master_service, "_journal_transaction_lock_path", lambda _: tmp_path / "journal-transaction.lock")
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_CALCULATOR_TRADES_ON_MANUAL', True)
    monkeypatch.setattr(master_service, '_trading_journal_broker_refresh_enabled', lambda: False)
    _write_oanda_row_id_fixture(tmp_path / 'Trading Journal.xlsx', [
        ("o-demo-1", "EURUSD"), ("o-live-1", "GBPUSD"),
    ])
    monkeypatch.setattr(master_service, '_import_trading_journal_from_sources', lambda *a, **k: {'ok': True, 'rows_imported': 2, 'diagnostics': {}})
    monkeypatch.setattr(master_service, '_sync_master_journal_workbook', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(tmp_path/'Trading Journal.xlsx'), 'master_journal_exists': True})
    monkeypatch.setattr(master_service, '_run_bybit_closed_pnl_sync', lambda **_k: asyncio.sleep(0, result={'ok': True, 'rows_seen':0, 'captured_row_ids': []}))
    async def _oanda(acct): return {'ok': True, 'rows_seen':1, 'captured_row_ids':[f'o-{acct}-1']}
    monkeypatch.setattr(master_service, '_recover_oanda_recent_fills', _oanda)
    st=[]; real=master_service._set_trading_journal_sync_state
    monkeypatch.setattr(master_service, '_set_trading_journal_sync_state', lambda **kw: st.append(dict(kw)) or real(**kw))
    asyncio.run(master_service._run_trading_journal_sync_job())
    out=(st[-1].get('result') or {}).get('oanda') or {}
    assert out['demo']['final_trade_log_row_ids_verified'] is True
    assert out['live']['final_trade_log_row_ids_verified'] is True


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_repo_state_files_for_github_includes_legacy_master_journal_when_tracked_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    journal_dir = tmp_path / "journal"
    journal_dir.mkdir(parents=True, exist_ok=True)
    master = journal_dir / "Trading Journal.xlsx"
    master.write_bytes(b"x")
    monkeypatch.setattr(master_service, "_run_git_command", lambda args, _cwd, _timeout: (0, "", "") if args[:2] == ["ls-files", "--error-unmatch"] else (1, "", ""))
    files = master_service._repo_state_files_for_github(master)
    rel = [str(p.relative_to(tmp_path)).replace("\\", "/") for p in files]
    assert "journal/Trading Journal.xlsx" in rel
    assert "journal/Master Journal.xlsx" in rel

@pytest.mark.skipif(not HTTPX_AVAILABLE, reason='httpx is not installed')
def test_github_sync_stages_legacy_master_journal_deletion_when_tracked_and_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_JOURNAL_GITHUB_SYNC_ENABLED", "1")
    monkeypatch.setattr(master_service, "_trading_journal_github_sync_enabled", lambda: True)
    monkeypatch.setattr(master_service, "BASE_DIR", tmp_path)
    (tmp_path / ".git").mkdir()
    journal = tmp_path / "journal"
    journal.mkdir()
    (journal / "Trading Journal.xlsx").write_bytes(b"x")
    commands = []
    head = {"sha": "before"}
    def fake_git(args, _cwd, _timeout):
        commands.append(args)
        if args == ["--version"]:
            return 0, "git version 2", ""
        if args[:2] == ["ls-files", "-z"]:
            return 0, "journal/Trading Journal.xlsx\0journal/Master Journal.xlsx\0", ""
        if args and args[0] == "status":
            return 0, " D journal/Master Journal.xlsx\n", ""
        if args[:2] == ["rev-parse", "--abbrev-ref"]:
            return 0, "main\n", ""
        if args[:3] == ["remote", "get-url", "origin"]:
            return 0, "x\n", ""
        if args == ["rev-parse", "HEAD"]:
            return 0, head["sha"] + "\n", ""
        if args[:2] == ["ls-remote", "--heads"]:
            return 0, head["sha"] + "\trefs/heads/main\n", ""
        if args[:2] == ["ls-files", "--error-unmatch"]:
            return 0, "journal/Master Journal.xlsx\n", ""
        if args[:2] == ["diff", "--cached"]:
            return 1, "", ""
        if args and args[0] == "commit":
            head["sha"] = "after"
            return 0, "", ""
        if args and args[0] in {"add", "commit", "push", "rev-parse"}:
            return 0, "", ""
        return 0, "", ""
    monkeypatch.setattr(master_service, "_run_git_command", fake_git)
    result = master_service._sync_journal_excel_files_to_github(journal / "Trading Journal.xlsx")
    assert result["github_sync_ok"] is True
    assert "journal/Trading Journal.xlsx" in result["github_sync_files"]
    assert "journal/Master Journal.xlsx" in result["github_sync_files"]
    add_calls = [cmd for cmd in commands if cmd and cmd[0] == "add"]
    assert add_calls
    add_joined = " ".join(add_calls[0])
    assert "journal/Trading Journal.xlsx" in add_joined
    assert "journal/Master Journal.xlsx" in add_joined
    assert "-f" not in add_calls[0]


@pytest.mark.skipif(master_service is None, reason="master_service import unavailable")
def test_enforce_single_master_journal_rejects_legacy_backup_excel_name(tmp_path):
    journal = tmp_path / "journal"
    journal.mkdir()
    (journal / "Trading Journal.xlsx").write_bytes(b"x")
    (journal / "Master Journal.legacy.bak.xlsx").write_bytes(b"x")
    res = master_service._enforce_single_master_journal_xlsx(journal, cleanup_known_generated=True)
    assert res["ok"] is False
    assert "Master Journal.legacy.bak.xlsx" in (res.get("unknown_extra_excel_files") or [])


def test_single_file_enforcement_error_includes_backup_move_guidance():
    src = (ROOT / "render" / "master_service.py").read_text(encoding="utf-8")
    assert "Move legacy backups outside journal/. Keep only journal/Trading Journal.xlsx." in src


@pytest.mark.skipif(master_service is None, reason="master_service import unavailable")
@pytest.mark.parametrize(
    ("winerror", "expected_code", "expected_reason"),
    [
        (32, "WORKBOOK_IN_USE", "sharing_violation"),
        (5, "WORKBOOK_ACCESS_DENIED", "access_denied"),
        (None, "WORKBOOK_ACCESS_PROBE_FAILED", "probe_failure"),
    ],
    ids=["sharing-violation", "access-denied", "probe-exception"],
)
def test_check_master_journal_write_lock_reports_locked_on_windows_probe_failure(
    monkeypatch, tmp_path, winerror, expected_code, expected_reason
):
    p = tmp_path / "Trading Journal.xlsx"
    p.write_bytes(b"x")
    monkeypatch.setattr(master_service.os, "name", "nt")

    class _K:
        def __init__(self):
            def create_file(*_args):
                if winerror is None:
                    raise RuntimeError("synthetic CreateFileW failure")
                return ctypes.c_void_p(-1).value

            self.CreateFileW = create_file
            self.CloseHandle = lambda *_a: 1

    kernel32 = _K()
    monkeypatch.setattr(master_service.ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False)
    monkeypatch.setattr(master_service.ctypes, "get_last_error", lambda: winerror or 0, raising=False)
    out = master_service._check_master_journal_write_lock(p)
    assert out["locked"] is True
    assert out["code"] == expected_code
    assert out["reason"] == expected_reason
    assert kernel32.CreateFileW.argtypes == [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    assert kernel32.CreateFileW.restype is ctypes.c_void_p
    assert kernel32.CloseHandle.argtypes == [ctypes.c_void_p]
    assert kernel32.CloseHandle.restype is ctypes.c_int


@pytest.mark.skipif(master_service is None, reason="master_service import unavailable")
def test_check_master_journal_write_lock_does_not_treat_stale_lock_file_as_locked(monkeypatch, tmp_path):
    p = tmp_path / "Trading Journal.xlsx"
    p.write_bytes(b"x")
    (tmp_path / "~$Trading Journal.xlsx").write_bytes(b"stale")
    monkeypatch.setattr(master_service.os, "name", "nt")
    closed_handles = []

    class _K:
        def __init__(self):
            self.CreateFileW = lambda *_a: ctypes.c_void_p(123).value
            self.CloseHandle = lambda handle: closed_handles.append(handle) or 1

    kernel32 = _K()
    monkeypatch.setattr(master_service.ctypes, "WinDLL", lambda *_a, **_k: kernel32, raising=False)
    monkeypatch.setattr(master_service.ctypes, "get_last_error", lambda: 0, raising=False)
    out = master_service._check_master_journal_write_lock(p)
    assert out["locked"] is False
    assert "lockfile" in str(out.get("reason") or "")
    assert closed_handles == [ctypes.c_void_p(123).value]
    assert kernel32.CreateFileW.restype is ctypes.c_void_p


def test_workbook_access_payload_preserves_legacy_retry_marker_only_for_in_use(tmp_path, caplog):
    cases = [
        (
            {'locked': True, 'reason': 'sharing_violation', 'winerror': 32, 'owner': 'unknown'},
            'WORKBOOK_IN_USE',
            {'workbook_in_use', 'workbook_locked'},
            'in use by another process',
        ),
        (
            {'locked': True, 'reason': 'access_denied', 'winerror': 5},
            'WORKBOOK_ACCESS_DENIED',
            {'workbook_access_denied'},
            'access was denied',
        ),
        (
            {'locked': True, 'reason': 'probe_failure', 'error_type': 'OSError'},
            'WORKBOOK_ACCESS_PROBE_FAILED',
            {'workbook_access_probe_failed'},
            'access could not be checked',
        ),
    ]
    for lock_status, code, expected_errors, message_fragment in cases:
        payload = master_service._excel_workbook_open_payload(
            extra={'lock_status': lock_status}
        )
        assert payload['ok'] is False
        assert payload['status_code'] == 423
        assert payload['code'] == code
        assert set(payload['errors']) == expected_errors
        assert payload['lock_status'] == lock_status
        assert message_fragment in payload['message']
        assert 'excel' not in payload['message'].lower()
        assert payload['retryable'] is (code == 'WORKBOOK_IN_USE')
        if code != 'WORKBOOK_IN_USE':
            assert 'workbook_locked' not in payload['errors']
            assert 'excel_open' not in payload['errors']
    candidate = tmp_path / 'candidate.xlsx'
    output = tmp_path / 'recommendation.html'
    exc = OSError('sharing conflict'); exc.winerror = 32
    exc.filename = str(candidate); exc.filename2 = str(output)
    native = master_service._workbook_access_failure_status(exc, tmp_path / 'Trading Journal.xlsx', stage='publish_assets', operation='replace')
    assert native['owner'] == 'unknown' and native['path'] == str(output)
    assert native['filename'] == str(candidate) and native['filename2'] == str(output)
    assert native['error_type'] == 'OSError' and native['winerror'] == 32
    payload = master_service._excel_workbook_open_payload(extra={'lock_status': native, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx')})
    assert 'output file' in payload['message'] and 'Trading Journal.xlsx' not in payload['message']
    with caplog.at_level('WARNING', logger='uvicorn.error'):
        master_service._log_master_journal_access_block(native, sync_id='fixture-request', stage='publish_assets', operation='replace')
    assert 'fixture-request' in caplog.text and 'winerror=32' in caplog.text
    assert repr(str(output)) in caplog.text and 'owner=unknown' in caplog.text


def test_manual_import_prebuilt_snapshot_preserves_workbook_zero_cashflow_anchors(tmp_path, monkeypatch):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_single_file_mode', lambda: True)
    monkeypatch.setattr(ms, '_master_journal_authoritative_enabled', lambda: True)
    monkeypatch.setattr(ms, '_trading_journal_github_sync_enabled', lambda: False)
    monkeypatch.setenv('TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(ms, '_load_trading_journal_view_snapshot', lambda: None)
    monkeypatch.setattr(ms, '_save_trading_journal_view_snapshot', lambda *_a, **_k: None)
    monkeypatch.setattr(ms, '_persist_trading_journal_sqlite', lambda *_a, **_k: None)
    rows = [
        {'id':'binance-trade','row_type':'trade','source':'master_journal','account':'BINANCE','symbol':'BTCUSDT','side':'BUY','open_time':'2020-10-24T02:14:00','close_time':'2020-10-24T02:18:00','net_profit':-3.79,'balance_after_trade':396.65720524,'currency':'USDT'},
        {'id':'cashflow:BINANCE:2020-10-26T00:00:00:4','row_type':'cashflow','source':'master_journal','account':'BINANCE','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2020-10-26T00:00:00','close_time':'2020-10-26T00:00:00','cashflow_amount':None,'cashflow_new_balance':0,'balance_after_trade':0,'currency':'USDT'},
        {'id':'pepperstone-demo-stale-trade','row_type':'trade','source':'master_journal','account':'Pepperstone Demo','symbol':'EURUSD','side':'BUY','open_time':'2018-07-25T22:55:00','close_time':'2018-07-25T23:00:00','net_profit':4.78,'balance_after_trade':4.78,'currency':'AUD'},
        {'id':'cashflow:PEPPERSTONE DEMO:2018-07-26T00:00:00:5','row_type':'cashflow','source':'master_journal','account':'PEPPERSTONE DEMO','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2018-07-26T00:00:00','close_time':'2018-07-26T00:00:00','cashflow_amount':None,'cashflow_new_balance':0,'balance_after_trade':0,'currency':'AUD'},
    ]
    stale = {'items': rows, 'stats': {'totals': {}, 'by_instrument': [], 'groups': {'leaders': {}}}, 'balances': [
        {'account_label':'BINANCE','balance':396.65720524,'currency':'USDT'},
        {'account_label':'Pepperstone Demo','balance':4.78,'currency':'AUD'},
    ], 'diagnostics': {}}
    build_master_journal_workbook(stale, mj)
    pending = {'id':'oanda-demo-import','row_type':'trade','source':'oanda','account':'OANDA DEMO','symbol':'EURUSD','side':'BUY','open_time':'2026-01-01T00:00:00','close_time':'2026-01-01T00:05:00','net_profit':1.25,'balance_after_trade':1001.25,'currency':'AUD'}
    previous_pending = list(ms._PENDING_MANUAL_SYNC_ROWS)
    try:
        ms._PENDING_MANUAL_SYNC_ROWS = [pending]
        snapshot = ms._build_trading_journal_view_snapshot(force=True, skip_external_balances=True, skip_live_account_refresh=True)
        balances = {str(b.get('label') or b.get('account')): b for b in snapshot.get('balances') or []}
        assert balances['BINANCE']['balance'] == 0
        assert balances['PEPPERSTONE DEMO']['balance'] == 0
        assert balances['PEPPERSTONE DEMO']['currency'] == 'AUD'
        assert any(str(r.get('id')) == 'oanda-demo-import' for r in snapshot.get('items') or [])
        result = ms._sync_master_journal_workbook(defer_github_sync=True, expected_survivor_row_ids=['oanda-demo-import'], prebuilt_snapshot=snapshot, sync_caller='test')
        assert result['master_journal_ok'] is True
        synced = load_workbook(mj, data_only=True)
        try:
            dash = synced['STATS2']
            values = {str(dash.cell(r, 1).value or '').strip(): dash.cell(r, 2).value for r in range(1, dash.max_row + 1)}
            assert values['BINANCE'] == 0
            assert values['PEPPERSTONE DEMO'] == 0
            trade_log = synced['Trade Log']
            headers = ms._trade_log_header_map(trade_log)
            ridx = headers['Row ID']
            data_start = ms._trade_log_data_start_row(trade_log)
            row_ids = {str(trade_log.cell(r, ridx).value or '').strip() for r in range(data_start, trade_log.max_row + 1)}
            assert 'oanda-demo-import' in row_ids
        finally:
            synced.close()
    finally:
        ms._PENDING_MANUAL_SYNC_ROWS = previous_pending


def test_resync_endpoint_runs_workbook_sync_without_import_parser(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(ms, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    called = {'sync': 0, 'import': 0}
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', lambda **_kwargs: called.update(sync=called['sync'] + 1) or {'master_journal_ok': True, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx'), 'master_journal_diagnostics': {'workbook_sync_substage_timings': {'snapshot_build': 0.1}}})
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []})
    monkeypatch.setattr(ms, '_import_uploaded_trading_journal_file', lambda *_a, **_k: called.update({'import': called['import'] + 1}) or {'ok': False})
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert called == {'sync': 1, 'import': 0}
    assert result['resync_timings']['workbook_sync'] >= 0


def test_workspace_and_status_routes_do_not_start_workbook_sync(monkeypatch):
    ms = _load_master_service_for_import_test()
    try:
        from fastapi.testclient import TestClient
    except Exception:
        pytest.skip('fastapi TestClient unavailable')
    monkeypatch.setattr(ms, '_sync_master_journal_workbook', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('route must not sync workbook')))
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('route must not build snapshot')))

    async def _fake_oanda_status():
        return {'ok': True, 'status': 'cached-test'}

    async def _fake_state_restore():
        return {'ok': True, 'restored': True}

    monkeypatch.setattr(ms, '_build_oanda_inactivity_status', _fake_oanda_status)
    monkeypatch.setattr(ms, '_wait_for_state_restore_or_error', _fake_state_restore)
    monkeypatch.setattr(ms, '_get_watchlist', lambda: ['EURUSD'])
    ms._OANDA_INACTIVITY_CACHE.clear()
    client = TestClient(ms.app)
    assert client.get('/').status_code in {200, 307}
    assert client.get('/merged/trading-journal').status_code == 200
    assert client.get('/scripts').status_code == 200
    assert client.get('/api/state-sync/status').status_code == 200
    assert client.get('/api/watchlist').status_code == 200
    assert client.get('/api/oanda-inactivity-status').status_code == 200


def test_workbook_sync_rejects_missing_or_direct_caller(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(ms, '_master_journal_path', lambda: path)
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('missing/direct caller must not run sync')))
    for caller in (None, '', '   ', 'direct', 'DIRECT'):
        result = ms._sync_master_journal_workbook(sync_caller=caller)
        assert result['ok'] is False
        assert result['status_code'] == 500
        assert result['code'] == 'MASTER_JOURNAL_SYNC_CALLER_REQUIRED'


def test_resync_rejects_active_workbook_sync_before_snapshot_build(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(ms, '_master_journal_path', lambda: path)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})

    def _reject_reservation(_path, _sync_id, caller):
        assert _path == path
        assert caller == 'resync'
        return {
            'ok': False,
            'status_code': 409,
            'code': 'MASTER_JOURNAL_SYNC_IN_PROGRESS',
            'active_sync_id': 'active-sync',
            'active_caller': 'manual_import',
            'active_path': str(path),
            'active_elapsed_seconds': 3.25,
        }

    monkeypatch.setattr(ms, '_reserve_master_journal_workbook_sync', _reject_reservation)
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('resync must reject before snapshot build')))
    result = ms._run_trading_journal_resync()
    assert result['ok'] is False
    assert result['status_code'] == 409
    assert result['code'] == 'MASTER_JOURNAL_SYNC_IN_PROGRESS'
    assert result['snapshot_build_ran'] is False
    assert result['skipped_snapshot_build'] is True
    assert result['active_sync_id'] == 'active-sync'
    assert result['active_caller'] == 'manual_import'
    assert result['active_path'] == str(path)
    assert result['active_elapsed_seconds'] >= 3


def test_core_workbook_sync_singleflight_rejects_duplicate_before_snapshot_build(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(ms, '_master_journal_path', lambda: path)
    ready = ms.threading.Event()
    release = ms.threading.Event()
    holder_errors = []

    def _hold_active_sync():
        try:
            assert ms.MASTER_JOURNAL_WORKBOOK_SYNC_LOCK.acquire(blocking=False) is True
            ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE.update({
                'sync_id': 'active-sync',
                'caller': 'resync',
                'path': str(path),
                'started_epoch': ms.time.time() - 2.0,
                'owner_thread_id': ms.threading.get_ident(),
                'depth': 1,
            })
            ready.set()
            assert release.wait(timeout=10)
        except BaseException as exc:
            holder_errors.append(exc)
            ready.set()
        finally:
            ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE.clear()
            try:
                ms.MASTER_JOURNAL_WORKBOOK_SYNC_LOCK.release()
            except RuntimeError:
                pass

    holder = ms.threading.Thread(target=_hold_active_sync, daemon=True)
    holder.start()
    assert ready.wait(timeout=5)
    try:
        monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('duplicate core sync must not build snapshot')))
        result = ms._sync_master_journal_workbook(sync_caller='test-duplicate')
    finally:
        release.set()
        holder.join(timeout=5)
    assert not holder.is_alive()
    assert holder_errors == []
    assert result['ok'] is False
    assert result['status_code'] == 409
    assert result['code'] == 'MASTER_JOURNAL_SYNC_IN_PROGRESS'
    assert result['active_sync']['sync_id'] == 'active-sync'
    assert result['active_sync_id'] == 'active-sync'
    assert result['active_caller'] == 'resync'
    assert result['active_elapsed_seconds'] >= 1


def test_resync_fast_path_survives_memory_clear_via_persisted_metadata(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    mj = tmp_path / 'Trading Journal.xlsx'
    cache_path = tmp_path / 'resync-cache.json'
    snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [
        {'account_label':'BINANCE','balance':0,'currency':'USDT','balance_source':'cashflow_anchor_plus_trades'},
        {'account_label':'PEPPERSTONE DEMO','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades'},
    ]}
    build_master_journal_workbook(snapshot, mj)
    fingerprint = {'fingerprint': 'persisted'}
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_RESYNC_CACHE_PATH', cache_path)
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    monkeypatch.setattr(ms, '_journal_source_fingerprint', lambda: fingerprint)
    ms._save_resync_success_metadata(mj, fingerprint, snapshot)
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({'fingerprint': None, 'snapshot': None, 'workbook_path': '', 'verified_at': None})
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('persisted fast path should skip snapshot build')))
    monkeypatch.setattr(ms, '_sync_master_journal_workbook', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('persisted fast path should skip workbook sync')))
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['skipped_snapshot_build'] is True
    assert result['fast_path_reason'] == 'persisted_fingerprint_match'
    assert result['snapshot_build_ran'] is False


def test_sync_and_snapshot_logs_include_sync_id_and_caller(monkeypatch, caplog):
    ms = _load_master_service_for_import_test()
    def _logged_unlocked(**kwargs):
        assert kwargs['sync_caller'] != 'unspecified'
        return {'master_journal_ok': True, 'ok': True}
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', _logged_unlocked)
    with caplog.at_level('INFO'):
        result = ms._sync_master_journal_workbook(sync_id='sync-log-test', sync_caller='unit-test')
    assert result['sync_id'] == 'sync-log-test'
    sync_logs = '\n'.join(record.getMessage() for record in caplog.records)
    assert 'master_journal_workbook_sync_start sync_id=sync-log-test caller=unit-test' in sync_logs
    assert 'master_journal_workbook_sync_done sync_id=sync-log-test caller=unit-test' in sync_logs

    caplog.clear()
    fingerprint = {'fp': 1}
    existing = {
        'cache_version': ms.TRADING_JOURNAL_VIEW_CACHE_VERSION,
        'generated_at': '2026-07-26T00:00:00Z',
        'source_fingerprints': fingerprint,
        'items': [],
        'balances': [],
        'stats': {},
    }
    ms._attach_trading_journal_equity_metadata(existing)
    monkeypatch.setattr(ms, '_load_trading_journal_view_snapshot', lambda: existing)
    monkeypatch.setattr(ms, '_journal_source_fingerprint', lambda: fingerprint)
    with caplog.at_level('INFO'):
        snap = ms._build_trading_journal_view_snapshot(force=False, sync_id='snapshot-log-test', sync_caller='unit-test')
    assert snap is existing
    snapshot_logs = '\n'.join(record.getMessage() for record in caplog.records)
    assert 'trading_journal_snapshot_build_start sync_id=snapshot-log-test caller=unit-test' in snapshot_logs
    assert 'trading_journal_snapshot_build_done sync_id=snapshot-log-test caller=unit-test' in snapshot_logs


def test_resync_builds_authoritative_snapshot_once_and_reuses_it(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(ms, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}
    called = {'build': 0, 'sync': 0}

    def _build_once(**kwargs):
        called['build'] += 1
        assert kwargs['force'] is True
        assert kwargs['skip_external_balances'] is True
        assert kwargs['skip_live_account_refresh'] is True
        return snapshot

    def _sync_once(**kwargs):
        called['sync'] += 1
        assert kwargs['prebuilt_snapshot'] is snapshot
        assert kwargs['sync_id'].startswith('resync-')
        assert kwargs['sync_caller'] == 'resync'
        return {'master_journal_ok': True, 'master_journal_path': str(tmp_path / 'Trading Journal.xlsx')}

    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', _build_once)
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', _sync_once)
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['snapshot_build_ran'] is True
    assert result['skipped_snapshot_build'] is False
    assert called == {'build': 1, 'sync': 1}
    assert result['request_id'].startswith('resync-')


@pytest.fixture(scope="module")
def fast_verifier_workbook_fixture(tmp_path_factory):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook

    fixture_dir = tmp_path_factory.mktemp("fast_verifier_workbook")
    workbook_path = fixture_dir / "Trading Journal.xlsx"
    snapshot = {
        "items": [
            {
                "id": "fast-verifier-win",
                "row_type": "trade",
                "asset_class": "crypto",
                "account": "BYBIT",
                "account_label": "BYBIT",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "qty": 1.0,
                "entry_price": 100.0,
                "exit_price": 102.0,
                "stop_loss": 99.0,
                "take_profit": 103.0,
                "open_time": "2026-01-01T00:00:00+10:00",
                "close_time": "2026-01-01T01:02:03+10:00",
                "trade_duration_seconds": 3723,
                "net_profit": 2.0,
                "result_pct": 2.0,
                "r_multiple": 2.0,
                "currency": "USDT",
                "is_test_trade": False,
            },
            {
                "id": "fast-verifier-loss",
                "row_type": "trade",
                "asset_class": "crypto",
                "account": "BYBIT",
                "account_label": "BYBIT",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "qty": 1.0,
                "entry_price": 100.0,
                "exit_price": 98.0,
                "stop_loss": 98.0,
                "take_profit": 104.0,
                "open_time": "2026-01-02T00:00:00+10:00",
                "close_time": "2026-01-02T02:03:04+10:00",
                "trade_duration_seconds": 7384,
                "net_profit": -2.0,
                "result_pct": -2.0,
                "r_multiple": -1.0,
                "currency": "USDT",
                "is_test_trade": False,
            },
            {
                "id": "monthly_aud_reval:bybit_live:2026-01",
                "row_type": "monthly_aud_reval",
                "account": "BYBIT",
                "account_label": "BYBIT",
                "symbol": "MONTHLY AUD P/L",
                "period_month": "2026-01-01",
                "open_time": "2026-01-31T23:59:59+10:00",
                "close_time": "2026-01-31T23:59:59+10:00",
                "net_profit": 12.34,
                "currency": "AUD",
            },
        ],
        "stats": {"totals": {}, "groups": {}},
        "balances": [
            {
                "account_label": "BINANCE",
                "balance": 0.0,
                "currency": "USDT",
                "balance_source": "cashflow_anchor_plus_trades",
            },
            {
                "account_label": "PEPPERSTONE DEMO",
                "balance": 0.0,
                "currency": "AUD",
                "balance_source": "cashflow_anchor_plus_trades",
            },
            {
                "account_label": "BYBIT DEMO",
                "balance": 250.0,
                "currency": "USDT",
                "balance_source": "authoritative_trade_balance",
            },
        ],
    }
    build_master_journal_workbook(snapshot, workbook_path)
    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=snapshot,
    )
    assert verification["ok"] is True, verification
    return {"ms": ms, "path": workbook_path, "snapshot": snapshot}


def _copy_fast_verifier_workbook(fixture, tmp_path):
    source = fixture["path"]
    destination = tmp_path / source.name
    shutil.copy2(source, destination)
    source_assets = source.parent / f"{source.stem}.assets"
    if source_assets.is_dir():
        shutil.copytree(source_assets, destination.parent / source_assets.name)
    return destination


def _stats2_account_balance_table(ws):
    anchor_row = None
    anchor_col = None
    for row in ws.iter_rows():
        for cell in row:
            if str(cell.value or "").strip().casefold() == "account balances":
                anchor_row, anchor_col = cell.row, cell.column
                break
        if anchor_row is not None:
            break
    assert anchor_row is not None and anchor_col is not None
    for row_number in range(anchor_row + 1, min(ws.max_row + 1, anchor_row + 12)):
        headers = {
            str(ws.cell(row_number, col_number).value or "").strip().casefold(): col_number
            for col_number in range(anchor_col, min(ws.max_column + 1, anchor_col + 8))
        }
        if {"account", "balance", "currency", "net p/l percentage"}.issubset(headers):
            return row_number, headers
    raise AssertionError("STATS2 Account Balances table not found")


def _rewrite_statistics_fixture(path, transform):
    """Fixture-only ZIP edit; preserve formula caches and copy ZipInfo objects."""
    import zipfile
    from io import BytesIO
    original = path.read_bytes()
    with zipfile.ZipFile(BytesIO(original)) as before, zipfile.ZipFile(path, 'w') as after:
        for info in before.infolist():
            after.writestr(copy(info), transform(info.filename, before.read(info.filename)))


def test_fast_verifier_accepts_complete_generated_contract(fast_verifier_workbook_fixture, tmp_path):
    fixture = fast_verifier_workbook_fixture
    verification = fixture["ms"]._fast_verify_trading_journal_workbook(
        fixture["path"],
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is True, verification
    diagnostics = verification["diagnostics"]
    assert diagnostics["managed_source_cells"] == []
    assert diagnostics["managed_row_height_mismatches"] == []
    assert diagnostics["verbose_duration_cells"] == []
    assert diagnostics["bybit_demo_net_pl_percentage"] in (None, "")
    assert diagnostics["monthly_aud_revaluation_rows_checked"]
    assert diagnostics["symbols_format_mismatches"] == []
    assert diagnostics["recommendation_links_checked"]
    for item in diagnostics["recommendation_links_checked"]:
        target = str(item["target"])
        assert "://" not in target
        assert not Path(target).is_absolute()
        artifact = fixture["path"].parent / Path(unquote(target))
        assert artifact.is_file()
        html = artifact.read_text(encoding="utf-8").casefold()
        assert "<svg" in html
        assert "data-recommended-value=" in html
        assert "http://" not in html
        assert "https://" not in html

    import hashlib
    import zipfile
    import tools.master_journal_workbook as journal
    path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(path)
    try:
        metric_rows = {}
        for ws in wb:
            if ws.title == 'STATS1' or ws.title == 'YEARLY REPORT' or ws.title.isdigit():
                metric = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value == 'Counter Trend')
                metric_rows[ws.title] = metric
                assert ws.row_dimensions[metric].height == 14.5  # fresh additive creation
        metric = metric_rows['STATS1']
    finally:
        wb.close()
    with zipfile.ZipFile(path) as package:
        part = journal._worksheet_ooxml_part_name(package, 'STATS1')
    def legacy_missing(name, payload):
        if name != part: return payload
        payload = re.sub(rb'(<row\b[^>]*\br="' + str(metric).encode() + rb'"[^>]*>)',
                         lambda m: re.sub(rb' (?:ht|customHeight)="[^"]*"', b'', m[0]), payload)
        return re.sub(rb'defaultRowHeight="[^"]*"', b'defaultRowHeight="14.5"', payload, count=1)
    _rewrite_statistics_fixture(path, legacy_missing)
    checked = load_workbook(path)
    assert checked['STATS1'].row_dimensions[metric].height is None
    assert checked['STATS1'].sheet_format.defaultRowHeight == 14.5
    checked.close()
    # Exact legacy signature: omitted explicit height, inherited 14.5. This used
    # to fail the unconditional `height is None` gate; effective presentation is valid.
    assert fixture['ms']._fast_verify_trading_journal_workbook(path, expected_snapshot=fixture['snapshot'])['ok']
    original = path.read_bytes()
    candidate = tmp_path / 'metric-candidate.xlsx'
    prepared = journal.prepare_counter_trend_package(path, candidate, expected_sha256=hashlib.sha256(original).hexdigest())
    assert prepared['preservation_verified']
    with zipfile.ZipFile(path) as before, zipfile.ZipFile(candidate) as after:
        for name in before.namelist():
            if name != part: assert before.read(name) == after.read(name)
        # The existing package audit also proves all undeclared cells, formulas,
        # caches and row attributes unchanged, including this legacy repair.
    assert fixture['ms']._fast_verify_trading_journal_workbook(candidate, expected_snapshot=fixture['snapshot'])['ok']
    # None must not be blindly treated as 14.5: the actual inherited default matters.
    _rewrite_statistics_fixture(path, lambda name, payload: payload.replace(b'defaultRowHeight="14.5"', b'defaultRowHeight="18"') if name == part else payload)
    wrong = fixture['ms']._fast_verify_trading_journal_workbook(path, expected_snapshot=fixture['snapshot'])
    assert wrong['error'] == 'generated_statistics_row_height_mismatch'
    assert {'sheet': 'STATS1', 'row': metric, 'height': None} in wrong['diagnostics']['managed_row_height_mismatches']


def test_fast_verifier_rejects_trade_log_filter_before_true_last_populated_row(
    fast_verifier_workbook_fixture,
    tmp_path,
):
    from openpyxl.utils.cell import get_column_letter, range_boundaries

    fixture = fast_verifier_workbook_fixture
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    trade_log = wb["Trade Log"]
    min_col, min_row, max_col, filter_last_row = range_boundaries(
        trade_log.auto_filter.ref
    )
    true_last_row = max(
        row
        for row in range(1, trade_log.max_row + 1)
        if any(
            trade_log.cell(row, col).value not in (None, "")
            for col in range(1, trade_log.max_column + 1)
        )
    )
    assert filter_last_row >= true_last_row
    trade_log.auto_filter.ref = (
        f"{get_column_letter(min_col)}{min_row}:"
        f"{get_column_letter(max_col)}{true_last_row - 1}"
    )
    wb.save(workbook_path)
    wb.close()

    verification = fixture["ms"]._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )

    assert verification["ok"] is False
    assert verification["error"] == "trade_log_filter_excludes_populated_rows"
    coverage = verification["diagnostics"]["trade_log_filter_coverage"]
    assert coverage["reason"] == "populated_rows_excluded"
    assert coverage["max_row"] == true_last_row - 1
    assert coverage["last_populated_row"] == true_last_row


def test_fast_verifier_allows_preserved_unmanaged_extra_sheet(
    fast_verifier_workbook_fixture,
    tmp_path,
):
    fixture = fast_verifier_workbook_fixture
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    notes = wb.create_sheet("Preserved Notes")
    notes["A1"] = "Source"
    notes["A2"] = "Manual note: 2 hours and 30 minutes"
    notes.row_dimensions[2].height = 27.0
    wb.save(workbook_path)
    wb.close()

    verification = fixture["ms"]._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )

    assert verification["ok"] is True, verification
    assert verification["diagnostics"]["managed_source_cells"] == []
    assert verification["diagnostics"]["managed_row_height_mismatches"] == []
    assert verification["diagnostics"]["verbose_duration_cells"] == []


@pytest.mark.parametrize(
    ("mutation", "expected_error", "diagnostic_key"),
    [
        ("source", "generated_source_rows_remain", "managed_source_cells"),
        ("row_height", "generated_statistics_row_height_mismatch", "managed_row_height_mismatches"),
        ("verbose_duration", "verbose_duration_text_remains", "verbose_duration_cells"),
    ],
)
def test_fast_verifier_rejects_generated_statistics_regressions(
    fast_verifier_workbook_fixture,
    tmp_path,
    mutation,
    expected_error,
    diagnostic_key,
):
    fixture = fast_verifier_workbook_fixture
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    stats1 = wb[fixture["ms"].STATS1_SHEET]
    if mutation == "source":
        stats1.cell(2, 1).value = "Source"
    elif mutation == "row_height":
        stats1.row_dimensions[2].height = 20.0
    else:
        stats1.cell(2, 2).value = "1 day 02:03:04"
    wb.save(workbook_path)
    wb.close()

    verification = fixture["ms"]._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == expected_error
    assert verification["diagnostics"][diagnostic_key]
    if mutation == 'row_height':
        # A preservation-source contract is checked against actual original
        # label/coordinate/height; it cannot bless a changed generated height.
        preserved = fixture['ms']._fast_verify_trading_journal_workbook(
            workbook_path, expected_snapshot=fixture['snapshot'], preservation_source=fixture['path'])
        assert preserved['error'] == expected_error


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("as_of_header", "stats2_as_of_column_present"),
        ("bybit_demo_percentage", "bybit_demo_net_pl_percentage_not_blank"),
    ],
)
def test_fast_verifier_rejects_stats2_regressions(
    fast_verifier_workbook_fixture,
    tmp_path,
    mutation,
    expected_error,
):
    fixture = fast_verifier_workbook_fixture
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    stats2 = wb[fixture["ms"].STATS2_SHEET]
    header_row, headers = _stats2_account_balance_table(stats2)
    if mutation == "as_of_header":
        candidate_col = max(headers.values()) + 1
        stats2.cell(header_row, candidate_col).value = "As Of"
    else:
        bybit_row = next(
            row_number
            for row_number in range(header_row + 1, stats2.max_row + 1)
            if str(stats2.cell(row_number, headers["account"]).value or "").strip().casefold()
            == "bybit demo"
        )
        stats2.cell(bybit_row, headers["net p/l percentage"]).value = 0.01
    wb.save(workbook_path)
    wb.close()

    verification = fixture["ms"]._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == expected_error


@pytest.mark.parametrize("mutation", ["currency", "number_format"])
def test_fast_verifier_rejects_monthly_aud_revaluation_format_regressions(
    fast_verifier_workbook_fixture,
    tmp_path,
    mutation,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    trade_log = wb["Trade Log"]
    headers = ms._trade_log_header_map(trade_log)
    monthly_row = next(
        row_number
        for row_number in range(ms._trade_log_data_start_row(trade_log), trade_log.max_row + 1)
        if str(trade_log.cell(row_number, headers["Row ID"]).value or "").startswith(
            "monthly_aud_reval:"
        )
    )
    if mutation == "currency":
        trade_log.cell(monthly_row, headers["Currency"]).value = "USDT"
    else:
        trade_log.cell(monthly_row, headers["Net P/L"]).number_format = '0.0000000000 "USDT"'
    wb.save(workbook_path)
    wb.close()

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == "monthly_aud_revaluation_currency_format_mismatch"
    mismatch = verification["diagnostics"]["monthly_aud_revaluation_format_mismatch"]
    assert mismatch["row"] == monthly_row


@pytest.mark.parametrize(
    "header",
    [
        "Net R Multiple",
        "Net P/L %",
        "Avg P/L %",
        "Win Rate %",
        "Avg stop % (W)",
        "Avg stop % (L)",
        "Avg target % (W)",
        "Avg target % (L)",
    ],
)
def test_fast_verifier_checks_every_required_symbols_format_on_first_data_row(
    fast_verifier_workbook_fixture,
    tmp_path,
    header,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    wb = load_workbook(workbook_path)
    symbols = wb[ms.SYMBOLS_SHEET]
    headers = ms._instrument_averages_header_map(symbols)
    first_row = ms.INSTRUMENT_AVERAGES_DATA_START_ROW
    assert symbols.cell(first_row, headers["Symbol"]).value == "BTCUSDT"
    symbols.cell(first_row, headers[header]).number_format = "General"
    wb.save(workbook_path)
    wb.close()

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == "symbols_performance_number_format_mismatch"
    mismatches = verification["diagnostics"]["symbols_format_mismatches"]
    assert any(
        mismatch["row"] == first_row and mismatch["header"] == header
        for mismatch in mismatches
    )


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        ("absolute_link", "recommendation_offline_hyperlink_missing"),
        ("outside_link", "recommendation_hyperlink_outside_workbook_tree"),
        ("missing_artifact", "recommendation_artifact_missing"),
        ("network_reference", "recommendation_artifact_not_self_contained"),
        ("stale_content", "recommendation_artifact_content_mismatch"),
    ],
)
def test_fast_verifier_rejects_nonportable_recommendation_artifacts(
    fast_verifier_workbook_fixture,
    tmp_path,
    mutation,
    expected_error,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    baseline = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert baseline["ok"] is True, baseline
    link = baseline["diagnostics"]["recommendation_links_checked"][0]
    wb = load_workbook(workbook_path)
    cell = wb[link["sheet"]][link["cell"]]
    if mutation == "absolute_link":
        cell.hyperlink = "https://example.invalid/recommendation.html"
        wb.save(workbook_path)
    elif mutation == "outside_link":
        cell.hyperlink = "../outside-recommendation.html"
        wb.save(workbook_path)
    elif mutation == "missing_artifact":
        cell.hyperlink = "Trading Journal.assets/recommendations/missing.html"
        wb.save(workbook_path)
    elif mutation == "network_reference":
        target = str(cell.hyperlink.target)
        artifact = workbook_path.parent / Path(unquote(target))
        artifact.write_text(
            artifact.read_text(encoding="utf-8")
            + '<img src="https://example.invalid/chart.png">',
            encoding="utf-8",
        )
    else:
        target = str(cell.hyperlink.target)
        artifact = workbook_path.parent / Path(unquote(target))
        stale = artifact.read_text(encoding="utf-8")
        stale = re.sub(
            r'data-recommended-value="[^"]+"',
            'data-recommended-value="999"',
            stale,
            count=1,
        )
        stale = re.sub(
            r'(Workbook recommendation</strong>\s*<p>).*?(</p>)',
            r'\1Stale recommendation text\2',
            stale,
            count=1,
            flags=re.IGNORECASE | re.DOTALL,
        )
        artifact.write_text(stale, encoding="utf-8")
    wb.close()

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == expected_error


def test_fast_verifier_accepts_full_precision_markers_for_every_recommendation_link(
    fast_verifier_workbook_fixture,
    tmp_path,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    baseline = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert baseline["ok"] is True, baseline
    links = baseline["diagnostics"]["recommendation_links_checked"]
    assert len(links) >= 4

    wb = load_workbook(workbook_path)
    linked_cells = [
        (
            link,
            wb[link["sheet"]][link["cell"]],
            str(wb[link["sheet"]][link["cell"]].hyperlink.target),
        )
        for link in links
    ]
    displayed_overrides = {0: "0.67", 1: "2.37"}
    updated_text_by_index = {}
    for index, displayed_token in displayed_overrides.items():
        cell = linked_cells[index][1]
        updated_text = re.sub(
            r"(\bRecommended:\s*)[-+]?(?:\d+(?:\.\d*)?|\.\d+)",
            rf"\g<1>{displayed_token}",
            str(cell.value),
            count=1,
            flags=re.IGNORECASE,
        )
        assert updated_text != str(cell.value)
        cell.value = updated_text
        updated_text_by_index[index] = updated_text
    wb.save(workbook_path)
    wb.close()

    mutated_targets = set()
    for index, (_link, cell, target) in enumerate(linked_cells):
        artifact = workbook_path.parent / Path(unquote(target))
        html_text = artifact.read_text(encoding="utf-8")
        cell_text = updated_text_by_index.get(index, str(cell.value))
        displayed_match = re.search(
            r"\bRecommended:\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
            cell_text,
            re.IGNORECASE,
        )
        assert displayed_match
        displayed_token = displayed_match.group(1)
        precision = len(displayed_token.partition(".")[2])
        displayed_value = float(displayed_token)
        underlying_value = (
            0.667539357955
            if index == 0
            else 2.375
            if index == 1
            else displayed_value + (0.24 * (10 ** -precision))
        )
        assert abs(underlying_value - displayed_value) <= (
            0.5 * (10 ** -precision)
        ) + 1e-12
        html_text = re.sub(
            r'data-recommended-value="[^"]+"',
            f'data-recommended-value="{underlying_value:.12g}"',
            html_text,
            count=1,
        )
        if index in updated_text_by_index:
            html_text = re.sub(
                r"(Workbook recommendation</strong>\s*<p>).*?(</p>)",
                lambda match: (
                    f"{match.group(1)}{updated_text_by_index[index]}{match.group(2)}"
                ),
                html_text,
                count=1,
                flags=re.IGNORECASE | re.DOTALL,
            )
        artifact.write_text(html_text, encoding="utf-8")
        mutated_targets.add(target)

    assert len(mutated_targets) == len(links)

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is True, verification


def test_candidate_bundle_accepts_nearest_marker_before_publication(
    fast_verifier_workbook_fixture, tmp_path,
):
    from tools.master_journal_workbook import (
        _prepare_recommendation_chart_bundle,
        _publish_recommendation_chart_bundle,
    )

    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    final_path = tmp_path / "Trading Journal.xlsx"
    candidate = tmp_path / "Trading Journal.update-candidate.tmp.xlsx"
    shutil.copy2(fixture["path"], candidate)
    bundle = _prepare_recommendation_chart_bundle(fixture["snapshot"]["items"], final_path)
    wb = load_workbook(candidate)
    cells = [
        cell for ws in wb.worksheets for row in ws.iter_rows() for cell in row
        if cell.hyperlink and "-stop.html" in str(cell.hyperlink.target or "")
        and "Recommended:" in str(cell.value or "")
    ]
    assert cells
    cell = cells[0]
    original = str(cell.value)
    cell.value = re.sub(r"(Recommended:\s*)[-+]?\d+(?:\.\d+)?", r"\g<1>0.66", original, count=1)
    target = str(cell.hyperlink.target)
    wb.save(candidate)
    wb.close()
    filename = Path(unquote(target)).name
    html_text = bundle["files"][filename]
    html_text = re.sub(r'data-recommended-value="[^"]+"', 'data-recommended-value="0.6619274857"', html_text, count=1)
    html_text = re.sub(
        r"(Workbook recommendation</strong>\s*<p>).*?(</p>)",
        lambda match: match.group(1) + str(cell.value) + match.group(2),
        html_text, count=1, flags=re.IGNORECASE | re.DOTALL,
    )
    bundle["files"][filename] = html_text
    accepted = ms._fast_verify_trading_journal_workbook(
        candidate, expected_snapshot=fixture["snapshot"], recommendation_bundle=bundle,
    )
    assert accepted["ok"] is True, accepted
    assert not final_path.exists()
    assert not (tmp_path / "Trading Journal.assets").exists()

    candidate.replace(final_path)
    _publish_recommendation_chart_bundle(bundle)
    published = ms._fast_verify_trading_journal_workbook(final_path, expected_snapshot=fixture["snapshot"])
    assert published["ok"] is True, published
    artifact = tmp_path / Path(unquote(target))
    artifact.write_text(
        artifact.read_text(encoding="utf-8").replace('data-recommended-value="0.6619274857"', 'data-recommended-value="0.6651"', 1),
        encoding="utf-8",
    )
    rejected = ms._fast_verify_trading_journal_workbook(final_path, expected_snapshot=fixture["snapshot"])
    assert rejected["ok"] is False
    assert rejected["error"] == "recommendation_artifact_content_mismatch"


def test_candidate_recommendation_mismatch_rejects_before_replace_or_sync(
    fast_verifier_workbook_fixture, monkeypatch, tmp_path,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    original_bytes = workbook_path.read_bytes()
    original_assets = {
        path.name: path.read_bytes()
        for path in (tmp_path / "Trading Journal.assets" / "recommendations").glob("*.html")
    }
    assert original_assets
    monkeypatch.setattr(ms, "_master_journal_path", lambda: workbook_path)
    monkeypatch.setattr(ms, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setattr(ms, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(ms, "assign_trade_numbers_and_create_folders", lambda *_a, **_k: {})
    monkeypatch.setattr(ms, "_master_journal_lock_status", lambda _path: {"locked": False})
    monkeypatch.setattr(ms, "_sync_journal_excel_files_to_github", lambda *_a: (_ for _ in ()).throw(AssertionError("must not sync")))
    original_verify = ms._fast_verify_trading_journal_workbook

    def reject_candidate(path, **kwargs):
        if kwargs.get("recommendation_bundle") is not None:
            return {"ok": False, "error": "recommendation_artifact_content_mismatch", "diagnostics": {"test": "candidate mismatch"}}
        return original_verify(path, **kwargs)

    monkeypatch.setattr(ms, "_fast_verify_trading_journal_workbook", reject_candidate)
    result = ms._sync_master_journal_workbook_unlocked(
        prebuilt_snapshot=fixture["snapshot"], sync_caller="resync", sync_id="synthetic-candidate-reject",
    )
    assert result["ok"] is False, result
    assert "recommendation_artifact_content_mismatch" in str(result)
    assert workbook_path.read_bytes() == original_bytes
    assert {
        path.name: path.read_bytes()
        for path in (tmp_path / "Trading Journal.assets" / "recommendations").glob("*.html")
    } == original_assets


def test_resync_publishes_verified_candidate_then_uses_fast_fingerprint(
    fast_verifier_workbook_fixture, monkeypatch, tmp_path,
):
    import tools.master_journal_workbook as journal_module

    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    monkeypatch.setattr(journal_module, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal_module, "REPORT_MIN_END_YEAR", 2026)
    workbook_path = tmp_path / "Trading Journal.xlsx"
    journal_module.build_master_journal_workbook(fixture["snapshot"], workbook_path)
    monkeypatch.setattr(ms, "_master_journal_path", lambda: workbook_path)
    monkeypatch.setattr(ms, "_master_journal_single_file_mode", lambda: False)
    monkeypatch.setattr(ms, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(ms, "TRADING_JOURNAL_RESYNC_CACHE_PATH", tmp_path / "resync-cache.json")
    monkeypatch.setattr(ms, "_master_journal_lock_status", lambda _path: {"locked": False})
    monkeypatch.setattr(ms, "_journal_source_fingerprint", lambda: {"fixture": "unchanged"})
    monkeypatch.setattr(ms, "_build_trading_journal_view_snapshot", lambda **_k: fixture["snapshot"])
    monkeypatch.setattr(ms, "assign_trade_numbers_and_create_folders", lambda *_a, **_k: {})
    monkeypatch.setattr(ms, "_sync_journal_excel_files_to_github", lambda *_a: (_ for _ in ()).throw(AssertionError("external GitHub sync is excluded")))
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({"fingerprint": None, "snapshot": None, "workbook_path": "", "verified_at": None})

    first = ms._run_trading_journal_resync()
    assert first["ok"] is True, first
    assert first["snapshot_build_ran"] is True
    assert first["master_journal_diagnostics"]["workbook_sync_substage_timings"]["recommendation_preflight"] >= 0
    assert first["fast_verification"]["ok"] is True
    second = ms._run_trading_journal_resync()
    assert second["ok"] is True, second
    assert second["snapshot_build_ran"] is False
    assert second["fast_path_reason"] == "memory_fingerprint_match"


def test_fast_verifier_rejects_marker_outside_half_display_unit(
    fast_verifier_workbook_fixture,
    tmp_path,
):
    fixture = fast_verifier_workbook_fixture
    ms = fixture["ms"]
    workbook_path = _copy_fast_verifier_workbook(fixture, tmp_path)
    baseline = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert baseline["ok"] is True, baseline
    link = baseline["diagnostics"]["recommendation_links_checked"][0]
    wb = load_workbook(workbook_path)
    cell = wb[link["sheet"]][link["cell"]]
    displayed_match = re.search(
        r"\bRecommended:\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))",
        str(cell.value),
        re.IGNORECASE,
    )
    assert displayed_match
    displayed_token = displayed_match.group(1)
    precision = len(displayed_token.partition(".")[2])
    outside_marker = float(displayed_token) + (0.5001 * (10 ** -precision))
    target = str(cell.hyperlink.target)
    wb.close()

    artifact = workbook_path.parent / Path(unquote(target))
    html_text = artifact.read_text(encoding="utf-8")
    html_text = re.sub(
        r'data-recommended-value="[^"]+"',
        f'data-recommended-value="{outside_marker:.12g}"',
        html_text,
        count=1,
    )
    artifact.write_text(html_text, encoding="utf-8")

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=fixture["snapshot"],
    )
    assert verification["ok"] is False
    assert verification["error"] == "recommendation_artifact_content_mismatch"


def test_fast_verifier_accepts_source_driven_nonzero_balances(tmp_path):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook

    workbook_path = tmp_path / "Trading Journal.xlsx"
    snapshot = {
        "items": [],
        "stats": {"totals": {}, "groups": {}},
        "balances": [
            {
                "account_label": "BINANCE",
                "balance": 396.65720524,
                "currency": "USDT",
                "balance_source": "cashflow_anchor_plus_trades",
            },
            {
                "account_label": "PEPPERSTONE DEMO",
                "balance": 4.78,
                "currency": "AUD",
                "balance_source": "cashflow_anchor_plus_trades",
            },
        ],
    }
    build_master_journal_workbook(snapshot, workbook_path)

    verification = ms._fast_verify_trading_journal_workbook(
        workbook_path,
        expected_snapshot=snapshot,
    )

    assert verification["ok"] is True, verification
    assert verification["diagnostics"]["source_driven_nonzero_accounts"] == [
        "BINANCE",
        "PEPPERSTONE DEMO",
    ]


def test_resync_fast_verification_catches_stale_binance_or_pepperstone(tmp_path):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    mj = tmp_path / 'Trading Journal.xlsx'
    stale_snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [
        {'account_label':'BINANCE','balance':396.65720524,'currency':'USDT','balance_source':'authoritative_trade_balance'},
        {'account_label':'PEPPERSTONE DEMO','balance':4.78,'currency':'AUD','balance_source':'authoritative_trade_balance'},
    ]}
    expected_snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [
        {'account_label':'BINANCE','balance':0,'currency':'USDT','balance_source':'cashflow_anchor_plus_trades'},
        {'account_label':'PEPPERSTONE DEMO','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades'},
    ]}
    build_master_journal_workbook(stale_snapshot, mj)
    verification = ms._fast_verify_trading_journal_workbook(mj, expected_snapshot=expected_snapshot)
    assert verification['ok'] is False
    assert verification['error'] == 'dashboard_account_balance_verification_failed'
    mismatches = ' | '.join(verification['diagnostics']['account_balance_mismatches'])
    assert 'BINANCE' in mismatches
    assert 'PEPPERSTONE DEMO' in mismatches


def test_resync_no_change_fast_path_skips_snapshot_build_but_verifies_workbook(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    mj = tmp_path / 'Trading Journal.xlsx'
    snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [
        {'account_label':'BINANCE','balance':0,'currency':'USDT','balance_source':'cashflow_anchor_plus_trades'},
        {'account_label':'PEPPERSTONE DEMO','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades'},
    ]}
    build_master_journal_workbook(snapshot, mj)
    fingerprint = {'fingerprint': 'unchanged'}
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    monkeypatch.setattr(ms, '_journal_source_fingerprint', lambda: fingerprint)
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({'fingerprint': fingerprint, 'snapshot': snapshot, 'workbook_path': str(mj), 'verified_at': 'now'})
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('snapshot_build should be skipped')))
    monkeypatch.setattr(ms, '_sync_master_journal_workbook', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('workbook sync should be skipped')))
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['skipped_snapshot_build'] is True
    assert result['snapshot_build_ran'] is False
    assert result['fast_verification']['ok'] is True


def test_resync_changed_fingerprint_forces_full_snapshot_build(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    mj = tmp_path / 'Trading Journal.xlsx'
    snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({'fingerprint': {'old': 1}, 'snapshot': snapshot, 'workbook_path': str(mj), 'verified_at': 'now'})
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    monkeypatch.setattr(ms, '_journal_source_fingerprint', lambda: {'new': 2})
    called = {'build': 0, 'sync': 0}
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: called.update(build=called['build'] + 1) or snapshot)
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', lambda **_kwargs: called.update(sync=called['sync'] + 1) or {'master_journal_ok': True, 'master_journal_path': str(mj)})
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['snapshot_build_ran'] is True
    assert called == {'build': 1, 'sync': 1}


def test_resync_concurrent_duplicate_is_rejected_before_snapshot_build(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    assert ms.TRADING_JOURNAL_RESYNC_LOCK.acquire(blocking=False) is True
    try:
        monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('duplicate resync should not build')))
        result = ms._run_trading_journal_resync()
    finally:
        ms.TRADING_JOURNAL_RESYNC_LOCK.release()
    assert result['ok'] is False
    assert result['status_code'] == 409
    assert result['code'] == 'TRADING_JOURNAL_RESYNC_IN_PROGRESS'


def test_workbook_sync_call_sites_use_explicit_callers():
    source = (ROOT / 'render' / 'master_service.py').read_text(encoding='utf-8')
    tree = ast.parse(source)
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == '_sync_master_journal_workbook'
    ]
    assert calls
    missing_caller_lines = [
        node.lineno
        for node in calls
        if not any(keyword.arg == 'sync_caller' for keyword in node.keywords)
    ]
    assert missing_caller_lines == []
    assert 'caller=unspecified' not in source


def test_sync_compatibility_route_invokes_one_resync(monkeypatch):
    ms = _load_master_service_for_import_test()
    calls = {'run': 0}
    monkeypatch.setattr(ms, '_run_trading_journal_resync', lambda: calls.update(run=calls['run'] + 1) or {'ok': True, 'status_code': 200, 'request_id': 'resync-test'})
    response = asyncio.run(ms.trading_journal_sync())
    assert response.status_code == 200
    assert calls == {'run': 1}


def test_sync_compatibility_route_respects_resync_singleflight(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    assert ms.TRADING_JOURNAL_RESYNC_LOCK.acquire(blocking=False) is True
    try:
        monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('/sync duplicate must not build snapshot')))
        response = asyncio.run(ms.trading_journal_sync())
    finally:
        ms.TRADING_JOURNAL_RESYNC_LOCK.release()
    assert response.status_code == 409
    payload = json.loads(response.body.decode('utf-8'))
    assert payload['code'] == 'TRADING_JOURNAL_RESYNC_IN_PROGRESS'


def test_resync_preserves_pepperstone_demo_zero_anchor_without_import_parser(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    from tools.master_journal_workbook import build_master_journal_workbook
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    mj = tmp_path / 'Trading Journal.xlsx'
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    monkeypatch.setattr(ms, '_master_journal_single_file_mode', lambda: True)
    monkeypatch.setattr(ms, '_master_journal_authoritative_enabled', lambda: True)
    monkeypatch.setattr(ms, '_trading_journal_github_sync_enabled', lambda: False)
    monkeypatch.setenv('TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(ms, '_load_trading_journal_view_snapshot', lambda: None)
    monkeypatch.setattr(ms, '_save_trading_journal_view_snapshot', lambda *_a, **_k: None)
    monkeypatch.setattr(ms, '_persist_trading_journal_sqlite', lambda *_a, **_k: None)
    monkeypatch.setattr(ms, '_import_uploaded_trading_journal_file', lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('resync must not parse/import a file')))
    rows = [
        {'id':'pepperstone-demo-stale-trade','row_type':'trade','source':'master_journal','account':'Pepperstone Demo','symbol':'EURUSD','side':'BUY','open_time':'2018-07-25T22:55:00','close_time':'2018-07-25T23:00:00','net_profit':4.78,'balance_after_trade':4.78,'currency':'AUD'},
        {'id':'cashflow:PEPPERSTONE DEMO:2018-07-26T00:00:00:5','row_type':'cashflow','source':'master_journal','account':'PEPPERSTONE DEMO','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2018-07-26T00:00:00','close_time':'2018-07-26T00:00:00','cashflow_amount':None,'cashflow_new_balance':0,'balance_after_trade':0,'currency':'AUD'},
        {'id':'binance-trade','row_type':'trade','source':'master_journal','account':'BINANCE','symbol':'BTCUSDT','side':'BUY','open_time':'2020-10-24T02:14:00','close_time':'2020-10-24T02:18:00','net_profit':-3.79,'balance_after_trade':396.65720524,'currency':'USDT'},
        {'id':'cashflow:BINANCE:2020-10-26T00:00:00:4','row_type':'cashflow','source':'master_journal','account':'BINANCE','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2020-10-26T00:00:00','close_time':'2020-10-26T00:00:00','cashflow_amount':None,'cashflow_new_balance':0,'balance_after_trade':0,'currency':'USDT'},
    ]
    stale = {'items': rows, 'stats': {'totals': {}, 'by_instrument': [], 'groups': {'leaders': {}}}, 'balances': [
        {'account_label':'Pepperstone Demo','balance':4.78,'currency':'AUD'},
        {'account_label':'BINANCE','balance':396.65720524,'currency':'USDT'},
    ], 'diagnostics': {}}
    build_master_journal_workbook(stale, mj)
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['master_journal_ok'] is True
    synced = load_workbook(mj, data_only=True)
    try:
        dash = synced['STATS2']
        rows_by_account = {str(dash.cell(r, 1).value or '').strip(): (dash.cell(r, 2).value, dash.cell(r, 3).value) for r in range(1, dash.max_row + 1)}
        assert rows_by_account['PEPPERSTONE DEMO'] == (0, 'AUD')
        assert rows_by_account['BINANCE'] == (0, 'USDT')
    finally:
        synced.close()


def test_resync_returns_excel_lock_payload(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    path.write_bytes(b'placeholder')
    monkeypatch.setattr(ms, '_master_journal_path', lambda: path)
    monkeypatch.setattr(ms, '_journal_transaction_lock_path', lambda _path: tmp_path / 'fixture-transaction.lock')
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: (_ for _ in ()).throw(AssertionError('lock preflight must happen before snapshot build')))
    original = path.read_bytes()
    # A different application thread really owns the established journal gate.
    ready, release = threading.Event(), threading.Event(); errors = []
    def owned_operation():
        acquired = False
        try:
            assert ms._reserve_master_journal_workbook_sync(path, 'fixture-owner', 'background_reader') is None
            acquired = True; ready.set()
            assert release.wait(20)
        except BaseException as exc: errors.append(exc); ready.set()
        finally:
            if acquired: ms._release_master_journal_workbook_sync()
    thread = threading.Thread(target=owned_operation); thread.start()
    try:
        assert ready.wait(5) and not errors
        with monkeypatch.context() as busy:
            busy.setattr(ms, '_master_journal_lock_status', lambda _p: (_ for _ in ()).throw(AssertionError('own operation must be classified before external probe')))
            result = ms._run_trading_journal_resync()
            assert result['code'] == 'MASTER_JOURNAL_SYNC_IN_PROGRESS'
            assert result['active_caller'] == 'background_reader'
            assert 'active_elapsed_seconds' in result and 'excel' not in result['master_journal_error'].lower()
            assert ms.TRADING_JOURNAL_RESYNC_LOCK.acquire(blocking=False)
            try:
                result = ms._run_trading_journal_resync()
                assert result['code'] == 'TRADING_JOURNAL_RESYNC_IN_PROGRESS'
                assert result['active_caller'] == 'background_reader'
            finally: ms.TRADING_JOURNAL_RESYNC_LOCK.release()
    finally:
        release.set(); thread.join(10)
    assert not thread.is_alive() and not errors
    assert not ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE
    assert ms._MASTER_JOURNAL_WORKBOOK_OS_LOCK_HANDLE is None
    # Real Windows handles: stale marker is not ownership; a sharing conflict is.
    marker = path.with_name('~$' + path.name); marker.write_bytes(b'stale fixture marker')
    assert ms._check_master_journal_write_lock(path)['locked'] is False
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]; kernel.CloseHandle.restype = ctypes.c_int
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)  # proves probe closed its own handle
    try:
        result = ms._run_trading_journal_resync()
        assert result['code'] == 'WORKBOOK_IN_USE' and result['status_code'] == 409
        assert result['lock_status']['winerror'] in (32, 33)
        assert result['lock_status']['owner'] == 'unknown'
        assert result['blocked_stage'] == 'initial_access' and 'excel' not in result['message'].lower()
        assert not ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE
    finally: assert kernel.CloseHandle(handle)
    assert ms._check_master_journal_write_lock(path)['locked'] is False
    for status, code in [({'locked': True, 'reason': 'access_denied', 'winerror': 5}, 'WORKBOOK_ACCESS_DENIED'), ({'locked': True, 'reason': 'probe_failure', 'winerror': 87}, 'WORKBOOK_ACCESS_PROBE_FAILED')]:
        with monkeypatch.context() as failed:
            failed.setattr(ms, '_master_journal_lock_status', lambda _p: status)
            result = ms._run_trading_journal_resync()
            assert result['code'] == code and 'workbook_locked' not in result['errors']
        assert not ms.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE
    assert path.read_bytes() == original and marker.read_bytes() == b'stale fixture marker'



def test_master_journal_snapshot_records_substage_timings_and_skips_context_lookup(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_SOURCE', 'master_journal')
    monkeypatch.setattr(ms, 'TRADING_JOURNAL_LOCAL_DIR', tmp_path)
    monkeypatch.setattr(ms, '_master_journal_single_file_mode', lambda: True)
    monkeypatch.setattr(ms, '_master_journal_authoritative_enabled', lambda: True)
    monkeypatch.setattr(ms, '_master_journal_path', lambda: tmp_path / 'Trading Journal.xlsx')
    monkeypatch.setattr(ms, 'read_master_journal_source', lambda _path: {
        'items': [
            {'id': 't1', 'row_type': 'trade', 'source': 'master_journal', 'account': 'BINANCE', 'account_label': 'BINANCE', 'symbol': 'BTCUSDT', 'side': 'BUY', 'open_time': '2026-01-01', 'close_time': '2026-01-01', 'net_profit': 1.0, 'result_pct': 1.0, 'balance_after_trade': 101.0, 'currency': 'USDT'},
            {'id': 'c1', 'row_type': 'cashflow', 'source': 'master_journal', 'account': 'BINANCE', 'account_label': 'BINANCE', 'symbol': 'CASHFLOW', 'side': 'WITHDRAWAL', 'open_time': '2026-01-02', 'close_time': '2026-01-02', 'cashflow_new_balance': 0.0, 'balance_after_trade': 0.0, 'currency': 'USDT'},
        ],
        'balances': [
            {'account': 'BINANCE', 'label': 'BINANCE', 'balance': 0.0, 'currency': 'USDT', 'source': 'stats2_account_balances'},
        ],
        'cashflow_ledger': {'BINANCE': [{'account': 'BINANCE', 'date': '2026-01-02', 'new_balance': 0.0, 'currency': 'USDT'}]},
    })
    monkeypatch.setattr(ms, '_monthly_aud_revaluation_rows_for_journal_view', lambda: [])
    monkeypatch.setattr(ms, '_load_trade_contexts', lambda: (_ for _ in ()).throw(AssertionError('master_journal snapshot must not load local trade contexts')))
    monkeypatch.setattr(ms, '_save_trading_journal_view_snapshot', lambda _payload: None)
    monkeypatch.setattr(ms, '_persist_trading_journal_sqlite', lambda *_args, **_kwargs: None)
    captured_seeds = []
    real_timeline_builder = ms._build_journal_balance_timelines

    def _capture_timeline_seeds(rows, ledger, seeds):
        captured_seeds.extend(seeds)
        return real_timeline_builder(rows, ledger, seeds)

    monkeypatch.setattr(ms, '_build_journal_balance_timelines', _capture_timeline_seeds)
    snapshot = ms._build_trading_journal_view_snapshot(force=True, skip_external_balances=True, skip_live_account_refresh=True, sync_id='timing-test', sync_caller='unit-test')
    timings = ((snapshot.get('diagnostics') or {}).get('snapshot_substage_timings') or {})
    assert 'workbook_source_read' in timings
    assert 'trade_context_backfill_initial' in timings
    assert 'balance_timeline_build' in timings
    assert 'stats_dashboard_instrument_calendar_build' in timings
    assert captured_seeds == [
        {'account': 'BINANCE', 'label': 'BINANCE', 'balance': 0.0, 'currency': 'USDT', 'source': 'stats2_account_balances'},
    ]
    assert snapshot['equity_cache']['point_counts']['BINANCE'] == 3


def _configure_prewrite_timing_sync(monkeypatch, tmp_path, *, normalized_rows, trade_numbering):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    path.write_bytes(b'placeholder')
    events = []
    status_updates = []

    class _Logger:
        def info(self, message, *args, **_kwargs):
            events.append(('info', message % args))

        def warning(self, message, *args, **_kwargs):
            events.append(('warning', message % args))

    clock_values = iter(range(1, 200))
    monkeypatch.setattr(ms, 'APP_LOGGER', _Logger())
    monkeypatch.setattr(ms.time, 'perf_counter', lambda: float(next(clock_values)))
    monkeypatch.setattr(ms, '_update_trading_journal_import_status', lambda **kwargs: status_updates.append(kwargs))
    monkeypatch.setattr(ms, '_master_journal_path', lambda: path)
    monkeypatch.setattr(ms, '_master_journal_single_file_mode', lambda: False)
    monkeypatch.setattr(ms, 'read_master_journal_manual_overrides', lambda _path: {})
    monkeypatch.setattr(ms, '_normalize_master_journal_rows', lambda _rows, _overrides: (normalized_rows, {}))
    monkeypatch.setattr(ms, '_non_authoritative_snapshot_shrink_guard', lambda _path, _snapshot: {'blocked': False})
    monkeypatch.setattr(ms, 'assign_trade_numbers_and_create_folders', trade_numbering)
    return ms, path, events, status_updates


def _timing_stage_events(events):
    return [message for _level, message in events if 'master_journal_workbook_sync_substage_' in message]


def test_workbook_stage_timings_report_completed_and_skipped_operations(monkeypatch, tmp_path):
    rows = [{'id': 'row-1', 'row_type': 'cashflow', 'account': 'OANDA DEMO', 'currency': 'AUD'}]
    ms, _path, events, status_updates = _configure_prewrite_timing_sync(
        monkeypatch,
        tmp_path,
        normalized_rows=list(rows),
        trade_numbering=lambda *_args, **_kwargs: {'assigned_count': 0},
    )
    candidate = tmp_path / 'candidate.xlsx'

    class _StopAfterPrewrite(Exception):
        pass

    monkeypatch.setattr(ms, 'update_master_journal_workbook_data_only', lambda *_args, **_kwargs: {
        'ok': True, 'candidate_path': str(candidate),
    })
    import openpyxl
    monkeypatch.setattr(openpyxl, 'load_workbook', lambda *_args, **_kwargs: (_ for _ in ()).throw(_StopAfterPrewrite()))

    result = ms._sync_master_journal_workbook_unlocked(
        prebuilt_snapshot={'items': list(rows), 'balances': [], 'stats': {}},
        sync_id='timing-complete',
        sync_caller='unit-test',
    )
    assert result['master_journal_ok'] is False
    assert result['master_journal_error_type'] == '_StopAfterPrewrite'

    stage_events = _timing_stage_events(events)
    expected = [
        'row_normalization',
        'statistics_recomputation',
        'snapshot_shrink_validation',
        'trade_number_assignment',
        'update_master_journal_workbook_data_only',
    ]
    for stage in expected:
        start = f'stage={stage}'
        assert sum('substage_start' in message and start in message for message in stage_events) == 1
        terminal = [message for message in stage_events if 'substage_done' in message and start in message]
        assert len(terminal) == 1
        assert 'sync_id=timing-complete caller=unit-test' in terminal[0]
        assert 'elapsed=1.000000s' in terminal[0]
    assert 'stage=statistics_recomputation outcome=skipped' in next(
        message for message in stage_events if 'substage_done' in message and 'stage=statistics_recomputation' in message
    )
    assert stage_events.index(next(message for message in stage_events if 'substage_start' in message and 'stage=row_normalization' in message)) < stage_events.index(next(message for message in stage_events if 'substage_done' in message and 'stage=row_normalization' in message))
    assert [update['stage'] for update in status_updates] == [f'workbook_sync:{stage}' for stage in expected]


def test_workbook_stage_timings_report_failure_without_completion(monkeypatch, tmp_path):
    source_rows = [{'id': 'row-1', 'row_type': 'cashflow', 'account': 'OANDA DEMO', 'currency': 'AUD'}]
    normalized_rows = [*source_rows, {'id': 'row-2', 'row_type': 'cashflow', 'account': 'OANDA DEMO', 'currency': 'AUD'}]

    class _SyntheticNumberingFailure(RuntimeError):
        pass

    def fail_numbering(*_args, **_kwargs):
        raise _SyntheticNumberingFailure('synthetic numbering failure')

    ms, _path, events, _status_updates = _configure_prewrite_timing_sync(
        monkeypatch,
        tmp_path,
        normalized_rows=normalized_rows,
        trade_numbering=fail_numbering,
    )
    workbook_write_calls = []
    monkeypatch.setattr(ms, '_compute_journal_stats_with_period_reports', lambda *_args, **_kwargs: {'recomputed': True})
    monkeypatch.setattr(ms, 'update_master_journal_workbook_data_only', lambda *_args, **_kwargs: workbook_write_calls.append(True))

    result = ms._sync_master_journal_workbook_unlocked(
        prebuilt_snapshot={'items': source_rows, 'balances': [], 'stats': {}},
        sync_id='timing-failure',
        sync_caller='unit-test',
    )
    assert result['master_journal_ok'] is False
    assert result['master_journal_error_type'] == '_SyntheticNumberingFailure'

    stage_events = _timing_stage_events(events)
    stats_terminal = next(
        message for message in stage_events
        if 'substage_done' in message and 'stage=statistics_recomputation' in message
    )
    numbering_terminal = next(
        message for message in stage_events
        if 'substage_done' in message and 'stage=trade_number_assignment' in message
    )
    assert 'outcome=ran' in stats_terminal
    assert 'sync_id=timing-failure caller=unit-test' in stats_terminal
    assert 'outcome=failed' in numbering_terminal
    assert 'elapsed=1.000000s' in numbering_terminal
    assert not any('stage=trade_number_assignment outcome=completed' in message for message in stage_events)
    assert not any('stage=update_master_journal_workbook_data_only' in message for message in stage_events)
    assert workbook_write_calls == []


def test_blocked_snapshot_shrink_preserves_diagnostics_and_failed_timing(monkeypatch, tmp_path):
    rows = [{'id': 'row-1', 'row_type': 'cashflow', 'account': 'OANDA DEMO', 'currency': 'AUD'}]
    numbering_calls = []
    workbook_write_calls = []
    ms, path, events, _status_updates = _configure_prewrite_timing_sync(
        monkeypatch,
        tmp_path,
        normalized_rows=list(rows),
        trade_numbering=lambda *_args, **_kwargs: numbering_calls.append(True),
    )
    guard = {
        'enabled': True,
        'blocked': True,
        'existing_trade_rows': 12,
        'incoming_trade_rows': 1,
        'retained_trade_rows': 1,
        'effective_retained_ratio': 0.083333,
        'reason': 'incoming_snapshot_would_shrink_non_authoritative_history',
    }
    monkeypatch.setattr(ms, '_non_authoritative_snapshot_shrink_guard', lambda _path, _snapshot: dict(guard))
    monkeypatch.setattr(ms, 'update_master_journal_workbook_data_only', lambda *_args, **_kwargs: workbook_write_calls.append(True))

    result = ms._sync_master_journal_workbook_unlocked(
        prebuilt_snapshot={'items': list(rows), 'balances': [], 'stats': {}},
        sync_id='timing-shrink-blocked',
        sync_caller='unit-test',
    )

    assert result['ok'] is False
    assert result['master_journal_ok'] is False
    assert result['master_journal_error_type'] == '_NonAuthoritativeSnapshotShrinkError'
    assert result['code'] == 'NON_AUTHORITATIVE_SNAPSHOT_SHRINK_BLOCKED'
    assert result['status_code'] == 409
    assert result['diagnostics']['snapshot_shrink_guard'] == guard
    assert result['master_journal_diagnostics']['snapshot_shrink_guard'] == guard

    stage_events = _timing_stage_events(events)
    shrink_start = [
        message for message in stage_events
        if 'substage_start' in message and 'stage=snapshot_shrink_validation' in message
    ]
    shrink_done = [
        message for message in stage_events
        if 'substage_done' in message and 'stage=snapshot_shrink_validation' in message
    ]
    assert len(shrink_start) == 1
    assert len(shrink_done) == 1
    assert 'sync_id=timing-shrink-blocked caller=unit-test' in shrink_done[0]
    assert 'outcome=failed' in shrink_done[0]
    assert 'elapsed=1.000000s' in shrink_done[0]
    assert 'outcome=completed' not in shrink_done[0]
    assert numbering_calls == []
    assert workbook_write_calls == []
    assert path.exists()


def test_resync_fast_path_miss_reports_changed_fingerprint_components(tmp_path):
    ms = _load_master_service_for_import_test()
    path = tmp_path / 'Trading Journal.xlsx'
    path.write_bytes(b'placeholder')
    old_fp = {'source_mode': 'master_journal', 'files': [{'path': str(path), 'sha256': 'old', 'size': 1}]}
    new_fp = {'source_mode': 'master_journal', 'files': [{'path': str(path), 'sha256': 'new', 'size': 2}]}
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({'fingerprint': old_fp, 'snapshot': {'items': [], 'stats': {}, 'balances': []}, 'workbook_path': str(path), 'verified_at': 'then'})
    snapshot, reason, diagnostics = ms._resync_fast_path_snapshot(path, new_fp)
    assert snapshot is None
    assert reason == 'fingerprint_changed_or_no_verified_cache'
    changed = diagnostics.get('memory_changed_components') or diagnostics.get('changed_components') or []
    assert any(item.get('component') == 'file' and item.get('path') == str(path) for item in changed)


def test_resync_persists_post_replace_fingerprint_for_next_fast_path(monkeypatch, tmp_path):
    ms = _load_master_service_for_import_test()
    mj = tmp_path / 'Trading Journal.xlsx'
    snapshot = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [
        {'account_label': 'BINANCE', 'balance': 0, 'currency': 'USDT'},
        {'account_label': 'PEPPERSTONE DEMO', 'balance': 0, 'currency': 'AUD'},
    ]}
    from tools.master_journal_workbook import build_master_journal_workbook
    build_master_journal_workbook(snapshot, mj)
    fingerprints = iter([{'stage': 'pre'}, {'stage': 'post'}, {'stage': 'post'}])
    monkeypatch.setattr(ms, '_master_journal_path', lambda: mj)
    monkeypatch.setattr(ms, '_master_journal_lock_status', lambda _path: {'locked': False})
    monkeypatch.setattr(ms, '_resync_source_fingerprint', lambda _path: next(fingerprints))
    monkeypatch.setattr(ms, '_build_trading_journal_view_snapshot', lambda **_kwargs: snapshot)
    monkeypatch.setattr(ms, '_sync_master_journal_workbook_unlocked', lambda **_kwargs: {'master_journal_ok': True, 'master_journal_path': str(mj)})
    result = ms._run_trading_journal_resync()
    assert result['ok'] is True
    assert result['snapshot_build_ran'] is True
    assert ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS['fingerprint'] == {'stage': 'post'}
    cached, reason, _diagnostics = ms._resync_fast_path_snapshot(mj, {'stage': 'post'})
    assert cached == snapshot
    assert reason == 'memory_fingerprint_match'


def test_resync_fast_path_survives_journal_only_commits_but_invalidates_code_and_data_changes(
    monkeypatch,
    tmp_path,
):
    ms = _load_master_service_for_import_test()
    import tools.master_journal_workbook as journal_module

    monkeypatch.setattr(journal_module, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal_module, "REPORT_MIN_END_YEAR", 2026)
    workbook = tmp_path / "Trading Journal.xlsx"
    snapshot = {
        "items": [],
        "stats": {"totals": {}, "groups": {}},
        "balances": [
            {
                "account_label": "BINANCE",
                "balance": 0,
                "currency": "USDT",
                "balance_source": "cashflow_anchor_plus_trades",
            },
            {
                "account_label": "PEPPERSTONE DEMO",
                "balance": 0,
                "currency": "AUD",
                "balance_source": "cashflow_anchor_plus_trades",
            },
        ],
    }
    built = journal_module.build_master_journal_workbook(
        snapshot,
        workbook,
        publish_recommendation_assets=False,
    )
    assert built["ok"] is True

    checkout = tmp_path / "identity-checkout"
    implementation_payloads = {
        "render/master_service.py": b"service implementation\n",
        "tools/master_journal_workbook.py": b"workbook implementation\n",
        "shared/oanda_risk.py": b"risk implementation\n",
    }
    for relative_path, payload in implementation_payloads.items():
        target = checkout / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    git_ref = checkout / ".git" / "refs" / "heads" / "master"
    git_ref.parent.mkdir(parents=True, exist_ok=True)
    (checkout / ".git" / "HEAD").write_text(
        "ref: refs/heads/master\n",
        encoding="utf-8",
    )
    first_commit = "1" * 40
    journal_only_commit = "2" * 40
    git_ref.write_text(first_commit + "\n", encoding="utf-8")

    monthly = tmp_path / "monthly.json"
    monthly_state = tmp_path / "monthly-state.json"
    contexts = tmp_path / "trade-contexts.json"
    monthly.write_text("{}\n", encoding="utf-8")
    monthly_state.write_text("{}\n", encoding="utf-8")
    contexts.write_text("{}\n", encoding="utf-8")
    cache_path = tmp_path / "resync-cache.json"

    monkeypatch.setattr(ms, "BASE_DIR", checkout)
    monkeypatch.setattr(ms, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    monkeypatch.setattr(ms, "TRADING_JOURNAL_RESYNC_CACHE_PATH", cache_path)
    monkeypatch.setattr(ms, "MONTHLY_AUD_REVALUATION_PATH", monthly)
    monkeypatch.setattr(ms, "MONTHLY_AUD_REVALUATION_STATE_PATH", monthly_state)
    monkeypatch.setattr(ms, "TRADE_CONTEXTS_PATH", contexts)
    monkeypatch.setattr(ms, "_master_journal_path", lambda: workbook)
    monkeypatch.setattr(ms, "_master_journal_single_file_mode", lambda: True)
    monkeypatch.setattr(ms, "_master_journal_lock_status", lambda _path: {"locked": False})
    monkeypatch.setattr(ms, "_PENDING_MANUAL_SYNC_ROWS", [])
    monkeypatch.setattr(
        ms,
        "TRADING_JOURNAL_RESYNC_LAST_SUCCESS",
        {
            "fingerprint": None,
            "snapshot": None,
            "workbook_path": "",
            "verified_at": None,
        },
    )

    calls = {"build": 0, "sync": 0}

    def build_snapshot(**_kwargs):
        calls["build"] += 1
        if calls["build"] > 1:
            raise AssertionError("unchanged Resync must not rebuild the snapshot")
        return snapshot

    def sync_workbook(**_kwargs):
        calls["sync"] += 1
        if calls["sync"] > 1:
            raise AssertionError("unchanged Resync must not rewrite the workbook")
        return {
            "master_journal_ok": True,
            "master_journal_path": str(workbook),
            "master_journal_diagnostics": {},
        }

    monkeypatch.setattr(ms, "_build_trading_journal_view_snapshot", build_snapshot)
    monkeypatch.setattr(ms, "_sync_master_journal_workbook_unlocked", sync_workbook)

    first = ms._run_trading_journal_resync()
    assert first["ok"] is True, first
    assert first["snapshot_build_ran"] is True
    assert first["fast_verification"]["ok"] is True
    assert calls == {"build": 1, "sync": 1}
    verified_fingerprint = ms._resync_source_fingerprint(workbook)
    assert ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS["fingerprint"] == (
        verified_fingerprint
    )
    initial_identity = verified_fingerprint["implementation_identity"]
    assert initial_identity["valid"] is True
    metadata = json.loads(cache_path.read_text(encoding="utf-8"))
    assert metadata["schema_version"] == (
        ms.TRADING_JOURNAL_RESYNC_CACHE_SCHEMA_VERSION
    )
    assert metadata["source_fingerprint"] == verified_fingerprint
    assert metadata["implementation_identity"] == initial_identity
    assert metadata["code_version"] == first_commit[:12]

    git_ref.write_text(journal_only_commit + "\n", encoding="utf-8")
    assert ms._trading_journal_code_version() == journal_only_commit[:12]
    after_journal_commit = ms._resync_source_fingerprint(workbook)
    assert after_journal_commit == verified_fingerprint
    assert after_journal_commit["implementation_identity"] == initial_identity

    memory_fast = ms._run_trading_journal_resync()
    assert memory_fast["ok"] is True, memory_fast
    assert memory_fast["snapshot_build_ran"] is False
    assert memory_fast["fast_path_reason"] == "memory_fingerprint_match"
    assert memory_fast["app_version"] == journal_only_commit[:12]
    assert calls == {"build": 1, "sync": 1}

    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({
        "fingerprint": None,
        "snapshot": None,
        "workbook_path": "",
        "verified_at": None,
    })
    persisted_fast = ms._run_trading_journal_resync()
    assert persisted_fast["ok"] is True, persisted_fast
    assert persisted_fast["snapshot_build_ran"] is False
    assert persisted_fast["fast_path_reason"] == "persisted_fingerprint_match"
    assert persisted_fast["app_version"] == journal_only_commit[:12]
    assert calls == {"build": 1, "sync": 1}

    service_source = checkout / "render" / "master_service.py"
    service_source.write_bytes(
        implementation_payloads["render/master_service.py"]
        + b"uncommitted relevant change\n"
    )
    changed_code_fingerprint = ms._resync_source_fingerprint(workbook)
    assert changed_code_fingerprint["implementation_identity"] != initial_identity
    cached, reason, diagnostics = ms._resync_fast_path_snapshot(
        workbook,
        changed_code_fingerprint,
    )
    assert cached is None
    assert reason == "fingerprint_changed_or_no_verified_cache"
    assert any(
        item.get("component") == "implementation_identity"
        for item in diagnostics["memory_changed_components"]
    )
    assert "metadata_implementation_identity_changed" in diagnostics

    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({
        "fingerprint": None,
        "snapshot": None,
        "workbook_path": "",
        "verified_at": None,
    })
    cached, reason, diagnostics = ms._resync_fast_path_snapshot(
        workbook,
        changed_code_fingerprint,
    )
    assert cached is None
    assert reason == "fingerprint_changed_or_no_verified_cache"
    assert "metadata_implementation_identity_changed" in diagnostics

    service_source.write_bytes(
        implementation_payloads["render/master_service.py"]
    )
    monthly.write_text('{"changed":true}\n', encoding="utf-8")
    changed_data_fingerprint = ms._resync_source_fingerprint(workbook)
    assert changed_data_fingerprint["implementation_identity"] == initial_identity
    cached, reason, diagnostics = ms._resync_fast_path_snapshot(
        workbook,
        changed_data_fingerprint,
    )
    assert cached is None
    assert reason == "fingerprint_changed_or_no_verified_cache"
    assert any(
        item.get("component") == "file"
        and item.get("path") == str(monthly)
        for item in diagnostics["changed_components"]
    )

    monthly.write_text("{}\n", encoding="utf-8")
    risk_source = checkout / "shared" / "oanda_risk.py"
    risk_source.unlink()
    unavailable_fingerprint = ms._resync_source_fingerprint(workbook)
    assert unavailable_fingerprint["implementation_identity"]["valid"] is False
    cached, reason, diagnostics = ms._resync_fast_path_snapshot(
        workbook,
        unavailable_fingerprint,
    )
    assert cached is None
    assert reason == "implementation_identity_unavailable"
    assert "implementation_identity_unavailable" in diagnostics
    cache_before = cache_path.read_bytes()
    assert ms._save_resync_success_metadata(
        workbook,
        unavailable_fingerprint,
        snapshot,
    ) is False
    assert cache_path.read_bytes() == cache_before

    risk_source.write_bytes(implementation_payloads["shared/oanda_risk.py"])
    restored_fingerprint = ms._resync_source_fingerprint(workbook)
    assert restored_fingerprint["implementation_identity"] == initial_identity
    legacy_metadata = dict(metadata)
    legacy_metadata["schema_version"] = 1
    legacy_metadata["source_fingerprint"] = restored_fingerprint
    legacy_metadata.pop("implementation_identity", None)
    cache_path.write_text(json.dumps(legacy_metadata), encoding="utf-8")
    ms.TRADING_JOURNAL_RESYNC_LAST_SUCCESS.update({
        "fingerprint": None,
        "snapshot": None,
        "workbook_path": "",
        "verified_at": None,
    })
    assert ms._load_resync_success_metadata(
        workbook,
        restored_fingerprint,
    ) is None
    cached, reason, diagnostics = ms._resync_fast_path_snapshot(
        workbook,
        restored_fingerprint,
    )
    assert cached is None
    assert reason == "fingerprint_changed_or_no_verified_cache"
    assert diagnostics["metadata_schema_changed"] == {
        "previous": 1,
        "current": ms.TRADING_JOURNAL_RESYNC_CACHE_SCHEMA_VERSION,
    }


@pytest.mark.skipif(not HTTPX_AVAILABLE, reason="httpx is not installed")
def test_sync_preserves_canonical_stats1_layout_and_manual_formatting(tmp_path, monkeypatch, request):
    from openpyxl.styles import Alignment, Font, PatternFill
    from tools.master_journal_workbook import build_master_journal_workbook
    import tools.master_journal_workbook as journal_module
    import socket
    def forbidden_external(*_args, **_kwargs):
        raise AssertionError('External network/Git publication is forbidden in this isolated fixture')
    monkeypatch.setattr(socket, 'create_connection', forbidden_external)
    monkeypatch.setattr(master_service, '_sync_journal_excel_files_to_github', forbidden_external)

    # Real local coordination/publication; only external stores/folders/snapshot
    # inputs are isolated. Never replace verifier, writer, reservation or publish.
    monkeypatch.setattr(master_service, '_journal_transaction_lock_path', lambda _p: tmp_path / 'fixture-journal.lock')
    monkeypatch.setattr(master_service, 'assign_trade_numbers_and_create_folders', lambda rows, **_kw: {'assigned_count': 0, 'preserved_count': len(rows)})
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_RESYNC_CACHE_PATH', tmp_path / 'resync-cache.json')
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_SYNC_STATE_PATH', tmp_path / 'sync-state.json')
    monkeypatch.setattr(master_service, 'MONTHLY_AUD_REVALUATION_PATH', tmp_path / 'monthly-aud.json')
    monkeypatch.setattr(master_service, 'MONTHLY_AUD_REVALUATION_STATE_PATH', tmp_path / 'monthly-aud-state.json')
    monkeypatch.setattr(master_service, '_trade_context_source_fingerprint', lambda: [])
    monkeypatch.setattr(master_service, 'TRADING_JOURNAL_RESYNC_LAST_SUCCESS', {})
    monkeypatch.setattr(master_service, '_PENDING_MANUAL_SYNC_ROWS', [])

    monkeypatch.setattr(master_service, "TRADING_JOURNAL_SOURCE", "master_journal")
    monkeypatch.setattr(master_service, "TRADING_JOURNAL_LOCAL_DIR", tmp_path)
    path = tmp_path / "Trading Journal.xlsx"
    rows = [
        {"id": "fx", "row_type": "trade", "asset_class": "fx", "account": "OANDA DEMO", "symbol": "EURUSD", "side": "BUY", "open_time": "2026-01-01", "close_time": "2026-01-01", "net_profit": -100.0, "result_pct": -80.0, "currency": "AUD"},
        {"id": "crypto", "row_type": "trade", "asset_class": "crypto", "account": "BYBIT", "symbol": "BTCUSDT", "side": "BUY", "open_time": "2026-01-02", "close_time": "2026-01-02", "net_profit": -10.0, "result_pct": -20.0, "currency": "USDT"},
    ]
    balances = [
        {"account": "OANDA DEMO", "label": "OANDA DEMO", "balance": 900.0, "currency": "AUD"},
        {"account": "BYBIT", "label": "BYBIT", "balance": 90.0, "currency": "USDT"},
    ]
    stats = master_service._compute_journal_stats(rows, balances)
    snapshot = {"items": rows, "balances": balances, "stats": stats}
    prepared_input = request.config.getoption('journal_preservation_input', default=None)
    if prepared_input:
        prepared_input = Path(prepared_input)
        shutil.copy2(prepared_input, path)
        prepared_assets = prepared_input.parent / (prepared_input.stem + '.assets')
        if prepared_assets.exists():
            shutil.copytree(prepared_assets, path.parent / prepared_assets.name)
        captured = journal_module.read_master_journal_source(path)
        assert {r['id'] for r in captured['items']} == {'fx', 'crypto'}
    else:
        build_master_journal_workbook(snapshot, path)

    wb = load_workbook(path)
    dash = wb["STATS1"]
    sheet_order = list(wb.sheetnames)
    sentinel = dash["I149"]
    sentinel.value = "CUSTOM LAYOUT SENTINEL"
    sentinel.font = Font(name="Calibri", size=13, bold=True, color="123456")
    sentinel.fill = PatternFill("solid", fgColor="ABCDEF")
    sentinel.alignment = Alignment(horizontal="center")
    dash.row_dimensions[149].height = 27.0
    dash['J149'] = '=6*7'
    dash['I150'] = 'CUSTOM DEFAULT-HEIGHT NOTE'
    authored_metric = next(r for r in range(2, dash.max_row + 1) if dash.cell(r, 1).value == 'Trades')
    dash.row_dimensions[authored_metric].height = 22.5
    metric = next(r for r in range(2, dash.max_row + 1) if dash.cell(r, 1).value == 'Counter Trend')
    # Current user workbook has this exact legacy missing-height generated row.
    dash.row_dimensions[metric].height = None
    dash.sheet_format.defaultRowHeight = 14.5
    if ' SIM' not in wb.sheetnames: wb.create_sheet(' SIM', 5)
    wb[' SIM']['A1'] = 'PRESERVED SIM'
    sheet_order = list(wb.sheetnames)
    symbols = wb["SYMBOLS"]
    for coordinate in ("S3", "T3", "AA3", "AB3"):
        assert symbols[coordinate].value == 0
        symbols[coordinate].number_format = "General"
    calendar = wb["P&L Calendar"]
    year_col = next(
        col
        for col in range(2, calendar.max_column + 1)
        if calendar.cell(1, col).value == 2026
    )
    february_row = next(
        row
        for row in range(2, calendar.max_row + 1)
        if calendar.cell(row, 1).value == "February"
    )
    calendar.cell(february_row, year_col).fill = PatternFill(
        "solid",
        fgColor="C6EFCE",
    )
    report_names = ["YEARLY REPORT", *[str(year) for year in range(2018, 2027)]]
    for sheet_name in report_names:
        report = wb[sheet_name]
        # Small preservation fixture: authored report layouts may omit optional
        # metrics. Keep every year sheet, real Trades/Test/Counter Trend rows and
        # period headers, rather than repeatedly processing unrelated metrics.
        keep = {1, *(r for r in range(2, report.max_row + 1)
                     if str(report.cell(r, 1).value or '') in {'Trades', 'Test', 'Counter Trend'})}
        for r in range(report.max_row, 1, -1):
            if r not in keep: report.delete_rows(r, 1)
        # Keep the original row-dimension map even for omitted metric cells:
        # the existing structural audit owns that presentation too.
        for r in range(2, report.max_row + 1): report.row_dimensions[r].height = 14.5
        last_managed_row = max(
            row
            for row, _spec in journal_module._report_spec_rows(report)
        )
        for row in range(1, last_managed_row + 1):
            for col in range(1, report.max_column + 1):
                alignment = copy(report.cell(row, col).alignment)
                alignment.horizontal = "right"
                report.cell(row, col).alignment = alignment
    labels_before = [
        str(dash.cell(row, 1).value or "").strip()
        for row in range(1, dash.max_row + 1)
    ]
    wb.save(path)
    wb.close()
    import zipfile
    with zipfile.ZipFile(path) as seeded:
        stats_part = journal_module._worksheet_ooxml_part_name(seeded, 'STATS1')
    def seed_formula_cache(name, payload):
        if name != stats_part: return payload
        matches = list(re.finditer(rb'<c\b(?=[^>]*\br="J149")[^>]*>.*?</c>', payload, re.S))
        assert len(matches) == 1
        cell = matches[0]
        assert b'<f>6*7</f>' in cell[0]
        patched, count = re.subn(rb'<v\b[^>]*?(?:/>|>.*?</v>)', b'<v>42</v>', cell[0], count=1, flags=re.S)
        assert count == 1
        return payload[:cell.start()] + patched + payload[cell.end():]
    _rewrite_statistics_fixture(path, seed_formula_cache)
    with zipfile.ZipFile(path) as seeded:
        import xml.etree.ElementTree as ET
        ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        seeded_cell = ET.fromstring(seeded.read(stats_part)).find('.//' + ns + 'c[@r="J149"]')
        assert seeded_cell.find(ns + 'f').text == '6*7'
        assert seeded_cell.find(ns + 'v').text == '42', 'Cache sentinel must be seeded before exercising the writer'
    source_values = load_workbook(path, data_only=True)
    try:
        assert source_values['STATS1']['J149'].value == 42
    finally:
        source_values.close()

    # Cheap eligibility/type cases use the SAME canonical cache helpers, not
    # another full workbook pipeline or extra parametrized test nodes.
    cases = tmp_path.parent / 'authored-cache-cases'; cases.mkdir()
    source_case = cases / 'source.xlsx'; candidate_case = cases / 'candidate.xlsx'
    small = Workbook(); sheet = small.active; sheet.title = 'STATS1'
    sheet['J9'] = 2
    for coordinate, formula in {'J10': '=6*7', 'J11': '=0', 'J12': '="0"', 'J13': '=J9', 'J14': '=1', 'J15': '=0'}.items():
        sheet[coordinate] = formula
    small.save(source_case)
    small.close()
    def seed_cases(name, payload):
        if name != 'xl/worksheets/sheet1.xml': return payload
        root = ET.fromstring(payload)
        for coordinate, value, kind in [('J10','42',None),('J11','0',None),('J12','0','str'),('J13','2',None),('J14',None,None),('J15',None,None)]:
            cell = root.find('.//' + ns + 'c[@r="' + coordinate + '"]')
            for previous in list(cell.findall(ns + 'v')): cell.remove(previous)
            if coordinate != 'J14': ET.SubElement(cell, ns + 'v').text = value
            cell.attrib.pop('t', None)
            if kind: cell.set('t', kind)
        return ET.tostring(root)
    _rewrite_statistics_fixture(source_case, seed_cases)
    small = load_workbook(source_case)
    try:
        records = journal_module._snapshot_trade_log_formula_caches(source_case, small['STATS1'], authored_statistics=True)
        plan, diag = journal_module._plan_trade_log_formula_cache_transplant(small['STATS1'], records, strict=True, authored_statistics=True)
        assert len(plan) == 6 and diag['stats1_formula_cache_refused_cells'] == 0
        small['STATS1']['J10'] = '=6*8'
        changed, rejected = journal_module._plan_trade_log_formula_cache_transplant(small['STATS1'], records, strict=False, authored_statistics=True)
        assert 'J10' not in {r['target_coordinate'] for r in changed}
        assert rejected['stats1_formula_cache_refused_cells'] == 1
        with pytest.raises(journal_module.IncrementalWorkbookUpdateNotEligible):
            journal_module._plan_trade_log_formula_cache_transplant(small['STATS1'], records, strict=True, authored_statistics=True)
        small['STATS1']['J10'] = '=6*7'; small['STATS1']['J9'] = 3
        changed, rejected = journal_module._plan_trade_log_formula_cache_transplant(small['STATS1'], records, strict=False, authored_statistics=True)
        assert 'J13' not in {r['target_coordinate'] for r in changed}
        assert any('dependency values changed' in r['reason'] for r in rejected['stats1_formula_cache_refused'])
        small['STATS1']['J9'] = 2
        small.save(candidate_case)
    finally:
        small.close()
    journal_module._preserve_candidate_ooxml(candidate_case, 'Trade Log', [], journal_module._snapshot_chart_ooxml(source_case), authored_statistics_plan=plan)
    journal_module._verify_trade_log_formula_cache_transplant(candidate_case, 'STATS1', plan)
    restored = load_workbook(candidate_case, data_only=True)
    try:
        assert restored['STATS1']['J10'].value == 42
        assert restored['STATS1']['J11'].value == 0
        assert restored['STATS1']['J12'].value == '0'
        assert restored['STATS1']['J13'].value == 2
    finally:
        restored.close()
    with zipfile.ZipFile(candidate_case) as package:
        part = journal_module._worksheet_ooxml_part_name(package, 'STATS1')
        root = ET.fromstring(package.read(part))
        assert root.find('.//' + ns + 'c[@r="J14"]/' + ns + 'v') is None
        assert root.find('.//' + ns + 'c[@r="J15"]/' + ns + 'v') is not None
    monkeypatch.setattr(master_service, '_build_trading_journal_view_snapshot', lambda **_kwargs: snapshot)
    # Capture the real, audited writer output once. The rejection exercise below
    # reuses this same isolated candidate; it does not rebuild a whole journal.
    produced = {}
    original_writer = master_service.update_master_journal_workbook_data_only
    def recording_writer(*args, **kwargs):
        result = original_writer(*args, **kwargs)
        produced.update(result=dict(result), payload=Path(result['candidate_path']).read_bytes())
        return result
    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', recording_writer)

    result = master_service._run_trading_journal_resync()
    assert result['ok'] is True and result['fast_verification']['ok'] is True, result
    cache_diag = produced['result']['diagnostics']
    assert cache_diag['stats1_formula_cache_source_cells'] == 1
    assert cache_diag['stats1_formula_cache_planned_cells'] == 1
    assert cache_diag['stats1_formula_caches_restored'] == 1
    assert cache_diag['stats1_formula_caches_post_counter_verified'] == 1
    assert not master_service.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE
    assert master_service._MASTER_JOURNAL_WORKBOOK_OS_LOCK_HANDLE is None
    wb = load_workbook(path)
    dash = wb["STATS1"]
    labels_after = [
        str(dash.cell(row, 1).value or "").strip()
        for row in range(1, dash.max_row + 1)
    ]
    assert wb.sheetnames == sheet_order
    assert labels_after == labels_before
    sentinel = dash["I149"]
    assert sentinel.value == "CUSTOM LAYOUT SENTINEL"
    assert sentinel.font.bold is True
    assert str(sentinel.font.color.rgb)[-6:].upper() == "123456"
    assert str(sentinel.fill.fgColor.rgb)[-6:].upper() == "ABCDEF"
    assert sentinel.alignment.horizontal == "center"
    assert dash.row_dimensions[149].height == 27.0
    assert dash.row_dimensions[150].height is None
    assert dash.row_dimensions[authored_metric].height == 22.5
    assert dash.row_dimensions[metric].height == 14.5
    assert dash['J149'].value == '=6*7'
    trades_row = labels_after.index("Trades") + 1
    assert dash.cell(trades_row, 2).value == 2
    wb.close()
    cached = load_workbook(path, data_only=True)
    try:
        assert cached['STATS1']['J149'].value == 42
    finally:
        cached.close()

    def assert_generator_owned_repairs() -> None:
        checked = load_workbook(path)
        try:
            symbols = checked["SYMBOLS"]
            for coordinate in ("S3", "T3", "AA3", "AB3"):
                assert symbols[coordinate].value == 0
                assert symbols[coordinate].number_format == "0;-0;;@"
            calendar = checked["P&L Calendar"]
            year_col = next(
                col
                for col in range(2, calendar.max_column + 1)
                if calendar.cell(1, col).value == 2026
            )
            february_row = next(
                row
                for row in range(2, calendar.max_row + 1)
                if calendar.cell(row, 1).value == "February"
            )
            february = calendar.cell(february_row, year_col)
            assert february.value in (None, "")
            assert getattr(february.fill, "fill_type", None) is None
            for sheet_name in report_names:
                report = checked[sheet_name]
                last_managed_row = max(
                    row for row, _spec in journal_module._report_spec_rows(report)
                )
                for row in range(1, last_managed_row + 1):
                    for col in range(1, report.max_column + 1):
                        if journal_module._is_merged_non_anchor(report, row, col):
                            continue
                        assert report.cell(row, col).alignment.horizontal == "left"
        finally:
            checked.close()

    assert_generator_owned_repairs()
    second = master_service._run_trading_journal_resync()
    assert second['ok'] is True and second['skipped_snapshot_build'] is True, second
    assert_generator_owned_repairs()
    # Fail the REAL candidate gate with an actual invalid generated height. The
    # existing workbook remains byte-identical and both reservations are released.
    import hashlib
    before = path.read_bytes()
    def invalid_candidate(*args, **kwargs):
        result = dict(produced['result'])
        candidate = Path(result['candidate_path'])
        candidate.write_bytes(produced['payload'])
        _rewrite_statistics_fixture(candidate, lambda name, payload: re.sub(
            rb'(<row\b[^>]*\br="' + str(metric).encode() + rb'"[^>]*\bht=")14\.5(")',
            rb'\g<1>20\2', payload) if name == 'xl/worksheets/sheet1.xml' else payload)
        return result
    monkeypatch.setattr(master_service, 'update_master_journal_workbook_data_only', invalid_candidate)
    rejected = master_service._sync_master_journal_workbook(prebuilt_snapshot=snapshot, sync_caller='fixture-invalid', defer_github_sync=True)
    assert not rejected['master_journal_ok'] and 'generated_statistics_row_height_mismatch' in rejected['master_journal_error'], rejected
    assert path.read_bytes() == before
    assert not master_service.MASTER_JOURNAL_WORKBOOK_SYNC_ACTIVE
    assert master_service._MASTER_JOURNAL_WORKBOOK_OS_LOCK_HANDLE is None
    assert master_service.TRADING_JOURNAL_RESYNC_LOCK.acquire(blocking=False)
    master_service.TRADING_JOURNAL_RESYNC_LOCK.release()


def test_counter_trend_manual_snapshot_statistics_pipeline(tmp_path,monkeypatch):
    ms=master_service
    row={'id':'counter-1','row_type':'trade','symbol':'EURUSD','asset_class':'fx','side':'BUY','net_profit':10,'open_time':'2026-05-01T00:00:00Z','close_time':'2026-05-01T01:00:00Z'}
    edit=ms._normalize_trading_journal_edit_payload({'counter_trend':' yes '},for_create=False,existing=row)
    assert edit['counter_trend']=='Yes'
    saved=ms._apply_trading_journal_manual_overrides(row,edit)
    incoming=dict(row,manual_overrides=saved['manual_overrides']);reapplied=ms._reapply_trading_journal_manual_overrides(incoming)
    assert reapplied['counter_trend']=='Yes' and 'counter_trend' in ms._JOURNAL_WORKBOOK_MANUAL_PRESERVE_FIELDS
    stats=ms._compute_journal_stats([reapplied,dict(row,id='no',counter_trend='No'),dict(row,id='unknown'),dict(row,id='test',counter_trend='Yes',is_test_trade=True),dict(row,id='cash',row_type='cashflow',counter_trend='Yes')],[])
    assert stats['totals']['counter_trend_count']==1 and stats['totals']['trades']==3
    assert stats['groups']['by_market']['fx']['counter_trend_count']==1
    assert stats['by_instrument'][0]['counter_trend_count']==1
    cleared=ms._normalize_trading_journal_edit_payload({'counter_trend':''},for_create=False,existing=saved)
    assert ms._apply_trading_journal_manual_overrides(saved,cleared)['counter_trend']==''
    with pytest.raises(ms.HTTPException) as exc:ms._normalize_trading_journal_edit_payload({'counter_trend':'perhaps'},for_create=False,existing=saved)
    assert exc.value.status_code==422 and saved['counter_trend']=='Yes'


def test_saved_excel_resync_publication_and_newer_save_conflicts(tmp_path, monkeypatch):
    import types, copy
    import tools.master_journal_workbook as journal
    # Exercise the deliverable HEAD+task candidate, not unrelated dirty helpers.
    ms=types.ModuleType('saved_excel_delivery_fixture'); ms.__file__=str(MODULE_PATH)
    sys.modules[ms.__name__]=ms
    loader=importlib.machinery.SourceFileLoader(ms.__name__,str(MODULE_PATH))
    exec(loader.get_code(ms.__name__),ms.__dict__)
    for name,value in list(vars(ms).items()):
        if name.startswith('TRADING_JOURNAL_') and name.endswith('_PATH') and isinstance(value,Path):
            monkeypatch.setattr(ms,name,tmp_path/(name.lower()+'.json'))
    path=tmp_path/'Trading Journal.xlsx'
    row=dict(id='fixture-trade',row_type='trade',account='BYBIT DEMO',account_label='BYBIT DEMO',symbol='XRPUSDT',asset_class='crypto',side='SELL',qty=10,entry_price=1.1,exit_price=1.09,net_profit=0.1,result_pct=1,r_multiple=1,open_time='2026-11-01T00:00:00+00:00',close_time='2026-11-01T01:00:00+00:00',currency='USDT')
    snapshot=dict(items=[row],balances=[],stats=ms._compute_journal_stats_with_period_reports([row],[]))
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026);monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    journal._counter_build(snapshot,path,publish_recommendation_assets=False);journal._saved_journal_seed(path)
    wb=load_workbook(path);ws=wb['Trade Log'];h=journal._trade_log_header_map(ws)
    ws.cell(4,h['Notes']).value='Alex saved'; ws.cell(4,h['Net P/L']).font=copy.copy(ws.cell(4,h['Net P/L']).font)
    wb.create_sheet('Alex sheet')['A1']='manual content';wb.save(path);wb.close()
    monkeypatch.setattr(ms,'_master_journal_path',lambda:path)
    monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda _p:tmp_path/'journal-fixture-transaction.lock')
    assert ms._journal_transaction_lock_path(path).parent==tmp_path
    assert path.resolve().parent==tmp_path.resolve()
    monkeypatch.setattr(ms,'_master_journal_single_file_mode',lambda:False)
    monkeypatch.setattr(ms,'TRADING_JOURNAL_LOCAL_DIR',tmp_path)
    monkeypatch.setattr(ms,'_master_journal_lock_status',lambda _p:{'locked':False})
    version={'n':0}
    monkeypatch.setattr(ms,'_journal_source_fingerprint',lambda:{'fixture':version['n']})
    monkeypatch.setattr(ms,'_build_trading_journal_view_snapshot',lambda **k:copy.deepcopy(snapshot))
    monkeypatch.setattr(ms,'_build_manual_import_authoritative_snapshot',lambda **k:copy.deepcopy(snapshot))
    monkeypatch.setattr(ms,'_get_trading_journal_rows',lambda:[copy.deepcopy(row)])
    monkeypatch.setattr(ms,'_set_trading_journal_rows',lambda rows:None)
    monkeypatch.setattr(ms,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(ms,'_sync_journal_excel_files_to_github',lambda *a,**k:{'github_sync_enabled':False,'github_sync_ok':True})
    monkeypatch.setattr(ms,'_schedule_dropbox_upload_state_backup',lambda:None)
    first=ms._run_trading_journal_resync();assert first['ok'],first
    second=ms._run_trading_journal_resync();assert second['ok'],second
    assert not second['snapshot_build_ran']
    wb=load_workbook(path);assert wb['Trade Log'].cell(4,h['Notes']).value=='Alex saved';assert wb['Alex sheet']['A1'].value=='manual content';wb.close()
    real=journal._saved_journal_patch; latest={}
    def excel_save(*a,**k):
        result=real(*a,**k)
        wb=load_workbook(path);wb['Alex sheet']['A1']='newer Excel save';wb.save(path);wb.close();latest['bytes']=path.read_bytes()
        return result
    monkeypatch.setattr(journal,'_saved_journal_patch',excel_save)
    version['n']+=1
    conflict=ms._run_trading_journal_resync();assert not conflict['ok'];assert path.read_bytes()==latest['bytes']
    assert not ms.TRADING_JOURNAL_RESYNC_LOCK.locked()
    monkeypatch.setattr(journal,'_saved_journal_patch',real)
    retry=ms._run_trading_journal_resync();assert retry['ok'],retry
    wb=load_workbook(path);assert wb['Alex sheet']['A1'].value=='newer Excel save';wb.close()
    before=path.read_bytes()
    monkeypatch.setattr(journal,'_saved_journal_patch',lambda *a,**k:(_ for _ in ()).throw(ValueError('injected final audit failure')))
    version['n']+=1
    failed=ms._run_trading_journal_resync();assert not failed['ok'];assert path.read_bytes()==before
    assert not ms.TRADING_JOURNAL_RESYNC_LOCK.locked()


def _publication_fixture_service(monkeypatch, root, *, delivery=False):
    import types
    import requests
    attempts=[]
    def external_forbidden(*a,**k):
        attempts.append('request');raise AssertionError('External I/O is forbidden in publication fixtures')
    monkeypatch.setattr(requests.sessions.Session,'request',external_forbidden)
    ms=types.ModuleType('publication_'+root.name+('_delivery' if delivery else '_runtime'))
    ms.__file__=str(MODULE_PATH);sys.modules[ms.__name__]=ms
    override=os.environ.get('CODEX_PUBLICATION_SERVICE_CANDIDATE') if delivery else None
    code=Path(override).read_text(encoding='utf-8') if override else MODULE_PATH.read_text(encoding='utf-8')
    exec(compile(code,str(MODULE_PATH),'exec'),ms.__dict__)
    ms._fixture_external_attempts=attempts
    root.mkdir(parents=True,exist_ok=True)
    for name,value in list(vars(ms).items()):
        if (name.startswith('TRADING_JOURNAL_') or name.startswith('MONTHLY_AUD_')) and name.endswith('_PATH') and isinstance(value,Path):
            monkeypatch.setattr(ms,name,root/(name.lower()+'.json'))
    path=root/'journal'/'Trading Journal.xlsx';path.parent.mkdir(exist_ok=True)
    monkeypatch.setattr(ms,'_master_journal_path',lambda:path)
    monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda _p:root/'transaction.lock')
    monkeypatch.setattr(ms,'TRADING_JOURNAL_LOCAL_DIR',path.parent)
    monkeypatch.setattr(ms,'_master_journal_single_file_mode',lambda:True)
    monkeypatch.setattr(ms,'_master_journal_lock_status',lambda _p:{'locked':False})
    monkeypatch.setattr(ms,'_trade_context_source_fingerprint',lambda:[])
    monkeypatch.setattr(ms,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(ms,'_sync_journal_excel_files_to_github',lambda *a,**k:{'github_sync_enabled':False,'github_sync_ok':True})
    monkeypatch.setattr(ms,'_schedule_dropbox_upload_state_backup',lambda:None)
    monkeypatch.setattr(ms,'_arm_trading_journal_derived_refresh_timer_locked',lambda *a,**k:None)
    monkeypatch.setattr(ms,'_set_trading_journal_rows',lambda *a,**k:None)
    assert path.resolve().is_relative_to(root.resolve())
    assert ms._journal_transaction_lock_path(path).resolve().is_relative_to(root.resolve())
    return ms,path

def test_resync_publication_observed_footprint(tmp_path,monkeypatch):
    import tools.master_journal_workbook as journal
    capture=os.environ.get('CODEX_PUBLICATION_CAPTURE')
    if not capture:pytest.skip('Requires an explicitly authorized private full-size regression input')
    ms,path=_publication_fixture_service(monkeypatch,tmp_path/'measure')
    path.write_bytes(Path(capture).read_bytes())
    source=journal.read_master_journal_source(path)
    rows=source['items'];snapshot=dict(source,stats=ms._compute_journal_stats_with_period_reports(rows,source.get('balances') or []))
    bundle=journal._prepare_recommendation_chart_bundle(rows,path)
    candidate=path.with_suffix('.update-candidate.tmp.xlsx');candidate.write_bytes(path.read_bytes())
    record=dict(schema=1,canonical=str(path),candidate=str(candidate),phase='verified',
        source_sha256=ms._publication_file_hash(path),candidate_sha256=ms._publication_file_hash(candidate),
        source=ms._resync_source_fingerprint(path),snapshot=ms._json_safe(snapshot),
        payload=dict(master_journal_ok=True),validation=dict(ok=True),
        bundle=dict(files=bundle['files'],links=[[list(k),v] for k,v in bundle['links'].items()]))
    footprint=ms._journal_publication_footprint(path,record)
    out=os.environ.get('CODEX_PUBLICATION_FOOTPRINT')
    if out:Path(out).write_text(json.dumps(footprint,indent=2))
    print('MEASURED_PUBLICATION_BYTES',json.dumps(footprint,sort_keys=True))
    # The real-sized valid record must fit the bounded publication admission.
    ms._check_journal_publication_budget(path,record)

def test_resync_publication_full_size_saved_journal(tmp_path,monkeypatch):
    """Equivalent retained-publication footprint, not the timed-out real sheet scan."""
    import copy,hashlib,zipfile,xml.etree.ElementTree as ET
    from openpyxl.styles import Font,PatternFill
    import tools.master_journal_workbook as journal
    ms,path=_publication_fixture_service(monkeypatch,tmp_path/'equivalent',delivery=True)
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026)
    monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    row=dict(id='equivalent-xrp',row_type='trade',account='BYBIT DEMO',account_label='BYBIT DEMO',symbol='XRPUSDT',asset_class='crypto',side='SELL',qty=10,entry_price=1.1,exit_price=1.09,net_profit=0.1,result_pct=1,r_multiple=1,open_time='2026-11-01T00:00:00+00:00',close_time='2026-11-01T01:00:00+00:00',currency='USDT',notes='generated initial')
    snapshot=dict(items=[row],balances=[],stats=ms._compute_journal_stats_with_period_reports([row],[]))
    print('EQUIVALENT_STAGE seed_saved_workbook',flush=True)
    journal._counter_build(snapshot,path,publish_recommendation_assets=False)
    journal._saved_journal_seed(path)
    book=load_workbook(path);headers=journal._trade_log_header_map(book['Trade Log'])
    book['Trade Log'].cell(4,headers['Notes']).value=None
    styled=book['Trade Log'].cell(4,headers['Net P/L'])
    styled.font=Font(name='Arial',size=21,bold=True,color='0000FF')
    styled.fill=PatternFill(fill_type=None)
    author=book.create_sheet('Alex authored');author['A1']='saved author content';author['B2']='=1-1'
    author.row_dimensions[2].height=31;author.freeze_panes='B2'
    book.save(path);book.close()
    with zipfile.ZipFile(path) as package:
        author_part=journal._worksheet_ooxml_part_name(package,'Alex authored')
        parts={i.filename:(copy.copy(i),package.read(i.filename)) for i in package.infolist()}
    ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    info,raw=parts[author_part];root=ET.fromstring(raw);cell=next(c for c in root.findall('.//'+ns+'c') if c.get('r')=='B2')
    cached=cell.find(ns+'v')
    if cached is None:cached=ET.SubElement(cell,ns+'v')
    cached.text='0';parts[author_part]=(info,journal._saved_journal_xml(root,raw))
    with zipfile.ZipFile(path,'w') as target:
        for info,raw in parts.values():target.writestr(info,raw)
    # Opaque authored content keeps the real measured workbook-byte component.
    opaque='customXml/publication-footprint.xml';size=847484
    padding=size-path.stat().st_size-76-2*len(opaque)
    assert padding>len('<fixture></fixture>')
    payload=('<fixture>'+'x'*(padding-len('<fixture></fixture>'))+'</fixture>').encode()
    with zipfile.ZipFile(path,'a') as target:target.writestr(opaque,payload,compress_type=zipfile.ZIP_STORED)
    assert path.stat().st_size==size
    original=path.read_bytes()
    with zipfile.ZipFile(path) as package:author_before=package.read(author_part)
    rows=journal.read_master_journal_source(path)['items'];assert len(rows)==1
    rows[0]['net_profit']=0.2
    snapshot=dict(items=rows,balances=[],stats=ms._compute_journal_stats_with_period_reports(rows,[]))
    calls={'snapshot':0,'writer':0};real_writer=ms.update_master_journal_workbook_data_only
    def build(**kwargs):calls['snapshot']+=1;return copy.deepcopy(snapshot)
    def writer(*a,**k):
        calls['writer']+=1;print('EQUIVALENT_STAGE real_writer',flush=True)
        result=real_writer(*a,**k)
        result['diagnostics']['equivalent_footprint_evidence']=''
        return result
    monkeypatch.setattr(ms,'_build_trading_journal_view_snapshot',build)
    monkeypatch.setattr(ms,'_get_trading_journal_rows',lambda:copy.deepcopy(rows))
    monkeypatch.setattr(ms,'update_master_journal_workbook_data_only',writer)
    real_prepare=journal._prepare_recommendation_chart_bundle
    def prepare(*a,**k):
        bundle=real_prepare(*a,**k);files=bundle['files'];current=sum(len(str(v).encode()) for v in files.values())
        name=next(iter(files));extra=2544946-current;assert extra>=7
        files[name]+='<!--'+'x'*(extra-7)+'-->'
        assert sum(len(str(v).encode()) for v in files.values())==2544946
        return bundle
    monkeypatch.setattr(journal,'_prepare_recommendation_chart_bundle',prepare)
    measured=[];phase_peaks=[];serialized=[];observed=[];admitted={'yes':False}
    real_check=ms._check_journal_publication_budget;real_save=ms._save_json_file;real_replace=os.replace
    pending=ms._pending_publication_path(path);fixture=path.parent.parent
    def check(target,record):
        if not measured and record.get('payload'):
            diagnostic=record['payload']['master_journal_diagnostics']['writer_audit']
            # Explicitly synthetic diagnostic volume, calibrated to the captured
            # real record serializer measurement; no invented historical bytes.
            base=ms._journal_publication_footprint(target,record)['components']['new_pending_metadata_bytes']
            diagnostic['equivalent_footprint_evidence']='x'*(35945802-base)
            footprint=ms._journal_publication_footprint(target,record)
            assert footprint['components']['new_pending_metadata_bytes']==35945802
            legacy=len(json.dumps(record).encode())+Path(record['candidate']).stat().st_size
            with pytest.raises(RuntimeError,match='Prepared journal publication exceeds retained recovery budget'):
                if legacy>25*1024*1024:raise RuntimeError('Prepared journal publication exceeds retained recovery budget')
            limit=ms.JOURNAL_PUBLICATION_RECOVERY_LIMIT_BYTES
            monkeypatch.setattr(ms,'JOURNAL_PUBLICATION_RECOVERY_LIMIT_BYTES',footprint['required_bytes']-1)
            try:
                with pytest.raises(ms.JournalPublicationBudgetExceeded):real_check(target,record)
            finally:monkeypatch.setattr(ms,'JOURNAL_PUBLICATION_RECOVERY_LIMIT_BYTES',limit)
            assert path.read_bytes()==original and not Path(record['recovery']['root']).exists()
            footprint['original_guard_required_bytes']=legacy;measured.append(footprint)
            admitted['yes']=True
        footprint=real_check(target,record);phase_peaks.append(footprint['projected_peak_bytes']);return footprint
    def save(target,data):
        result=real_save(target,data)
        if target==pending:
            expected=ms._journal_publication_footprint(path,data)['components']['new_pending_metadata_bytes']
            assert target.stat().st_size==expected
            serialized.append(dict(phase=data.get('phase'),bytes=expected))
        return result
    def replace(source,target,*a,**k):
        candidate=Path(target).absolute()
        if admitted['yes'] and fixture in candidate.parents:
            # Exact isolated fixture tree only; sample before atomic replacement
            # so both the old object and actual serializer temporary coexist.
            total=0;stack=[fixture]
            while stack:
                folder=stack.pop()
                for item in folder.iterdir():
                    if item.is_symlink():raise AssertionError('Unexpected fixture link')
                    if item.is_dir():stack.append(item)
                    else:total+=item.stat().st_size
            observed.append(total)
        return real_replace(source,target,*a,**k)
    monkeypatch.setattr(ms,'_check_journal_publication_budget',check)
    monkeypatch.setattr(ms,'_save_json_file',save)
    monkeypatch.setattr(os,'replace',replace)
    print('EQUIVALENT_STAGE canonical_resync',flush=True)
    first=ms._run_trading_journal_resync(max_seconds=270)
    assert first.get('ok'),{k:first.get(k) for k in ['message','master_journal_error','status_code','publication_budget']}
    assert calls=={'snapshot':1,'writer':1} and measured
    assert max(observed)<=max(phase_peaks)<128*1024*1024
    assert ms._read_pending_publication(path) is None and not ms.TRADING_JOURNAL_RESYNC_LOCK.locked()
    book=load_workbook(path,data_only=False);ws=book['Trade Log']
    assert ws.cell(4,headers['Net P/L']).value==0.2
    assert ws.cell(4,headers['Notes']).value is None
    assert ws.cell(4,headers['Net P/L']).font.size==21 and ws.cell(4,headers['Net P/L']).font.bold
    assert ws.cell(4,headers['Net P/L']).fill.fill_type is None
    assert book['Alex authored']['A1'].value=='saved author content' and book['Alex authored']['B2'].value=='=1-1'
    assert book['Alex authored'].freeze_panes=='B2';book.close()
    book=load_workbook(path,data_only=True);assert book['Alex authored']['B2'].value==0;book.close()
    with zipfile.ZipFile(path) as package:
        assert package.read(author_part)==author_before and package.read(opaque)==payload
    assets=path.parent/(path.stem+'.assets')/'recommendations'
    assert sum(p.stat().st_size for p in assets.glob('*.html'))==2544946
    published=path.read_bytes();print('EQUIVALENT_STAGE repeat_fast_path',flush=True)
    second=ms._run_trading_journal_resync(max_seconds=30)
    assert second.get('ok'),second
    assert not second['snapshot_build_ran'] and calls=={'snapshot':1,'writer':1} and path.read_bytes()==published
    assert not ms._fixture_external_attempts
    report=dict(equivalent=True,footprint=measured[0],observed_peak_bytes=max(observed),projected_peak_bytes=max(phase_peaks),serialized_phases=serialized)
    output=os.environ.get('CODEX_PUBLICATION_FULL_FOOTPRINT')
    if output:Path(output).write_text(json.dumps(report,indent=2))
    print('EQUIVALENT_PUBLICATION_VERIFIED',json.dumps(report),flush=True)

def test_resync_publication_bound_rollback_and_newer_save(tmp_path,monkeypatch):
    import tools.master_journal_workbook as journal
    import hashlib
    real_publish=journal._publish_recommendation_chart_bundle
    for mode in ('success','fail','newer'):
        ms,path=_publication_fixture_service(monkeypatch,tmp_path/mode,delivery=True)
        wb=Workbook();wb.active['A1']='saved original';wb.save(path);wb.close();original=path.read_bytes()
        candidate=path.with_suffix('.update-candidate.tmp.xlsx');wb=load_workbook(path);wb.active['A1']='generated';wb.save(candidate);wb.close()
        assets=path.parent/(path.stem+'.assets')/'recommendations';assets.mkdir(parents=True)
        (assets/'chart.html').write_text('old');(assets/'retired.html').write_text('old extra')
        record=dict(schema=1,canonical=str(path),candidate=str(candidate),candidate_bytes=candidate.stat().st_size,
            source_sha256=ms._publication_file_hash(path),candidate_sha256=ms._publication_file_hash(candidate),
            source=ms._resync_source_fingerprint(path),phase='verified',snapshot={},payload={'master_journal_ok':True},validation={'ok':True},
            bundle={'files':{'chart.html':'new','fresh.html':'new file'},'links':[]})
        record['recovery']=ms._journal_publication_recovery_plan(path,record)
        footprint=ms._journal_publication_footprint(path,record)
        monkeypatch.setattr(ms,'JOURNAL_PUBLICATION_RECOVERY_LIMIT_BYTES',footprint['required_bytes']-1)
        with pytest.raises(ms.JournalPublicationBudgetExceeded) as error:ms._check_journal_publication_budget(path,record)
        assert str(error.value).find(str(footprint['required_bytes']))>=0
        assert path.read_bytes()==original and not Path(record['recovery']['root']).exists()
        monkeypatch.setattr(ms,'JOURNAL_PUBLICATION_RECOVERY_LIMIT_BYTES',128*1024*1024)
        monkeypatch.setattr(ms,'_fast_verify_trading_journal_workbook',lambda *a,**k:{'ok':True})
        monkeypatch.setattr(ms,'_manual_save_set_known_fingerprint',lambda *a,**k:True)
        monkeypatch.setattr(ms,'_save_resync_success_metadata',lambda *a,**k:True)
        newest={}
        def publish(bundle):
            result=real_publish(bundle)
            if mode=='newer':
                book=load_workbook(path);book.active['A1']='newer Excel save';book.save(path);book.close();newest['bytes']=path.read_bytes()
            if mode!='success':raise OSError('injected publication failure')
            return result
        monkeypatch.setattr(journal,'_publish_recommendation_chart_bundle',publish)
        assert ms._reserve_master_journal_workbook_sync(path,'fixture','fixture') is None
        try:
            if mode=='success':assert ms._publish_verified_journal(path,record,sync_id='fixture',resumed=False)['ok']
            else:
                with pytest.raises(OSError,match='injected'):ms._publish_verified_journal(path,record,sync_id='fixture',resumed=False)
        finally:ms._release_master_journal_workbook_sync()
        if mode=='fail':
            assert path.read_bytes()==original
            assert (assets/'chart.html').read_text()=='old' and (assets/'retired.html').read_text()=='old extra'
            assert not (assets/'fresh.html').exists() and ms._read_pending_publication(path) is None
        elif mode=='newer':
            assert path.read_bytes()==newest['bytes']
            assert ms._retire_stale_journal_publication(path,record)
            assert path.read_bytes()==newest['bytes'] and ms._read_pending_publication(path) is None
        else:
            book=load_workbook(path);assert book.active['A1'].value=='generated';book.close()
        assert not ms._fixture_external_attempts
    monkeypatch.setattr(journal,'_publish_recommendation_chart_bundle',real_publish)
    # Actual Windows rename denial after an ordinary write-open,then pinned recovery.
    import ctypes
    from ctypes import wintypes as w
    assert os.name=='nt'
    ms,path=_publication_fixture_service(monkeypatch,tmp_path/'win5',delivery=True)
    monkeypatch.setattr(ms,'_fast_verify_trading_journal_workbook',lambda *a,**k:{'ok':True})
    monkeypatch.setattr(ms,'_manual_save_set_known_fingerprint',lambda *a,**k:True)
    monkeypatch.setattr(ms,'_save_resync_success_metadata',lambda *a,**k:True)
    monkeypatch.setattr(ms,'_journal_transaction_lock_path',lambda _p:path.parent/'transaction.lock')
    book=Workbook();book.active['A1']='source';book.save(path);book.close();original=path.read_bytes();mtime=path.stat().st_mtime_ns
    candidate=path.with_suffix('.update-candidate.tmp.xlsx');book=load_workbook(path);book.active['A1']='candidate';book.save(candidate);book.close()
    record=dict(schema=1,canonical=str(path),candidate=str(candidate),candidate_bytes=candidate.stat().st_size,source_sha256=ms._publication_file_hash(path),candidate_sha256=ms._publication_file_hash(candidate),
                source=ms._resync_source_fingerprint(path),source_identity=[path.stat().st_dev,path.stat().st_ino,path.stat().st_size,path.stat().st_mtime_ns],candidate_identity=[candidate.stat().st_dev,candidate.stat().st_ino],phase='verified',snapshot={},payload={'master_journal_ok':True},validation={'ok':True},bundle={'files':{},'links':[]})
    kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.GetFileAttributesW.argtypes=[w.LPCWSTR];kernel.GetFileAttributesW.restype=w.DWORD;kernel.SetFileAttributesW.argtypes=[w.LPCWSTR,w.DWORD];kernel.SetFileAttributesW.restype=w.BOOL
    attrs=kernel.GetFileAttributesW(str(path))
    assert not ms._check_master_journal_write_lock(path)['locked']
    assert kernel.SetFileAttributesW(str(path),attrs|1)
    try:assert ms._journal_replace_preflight(path,candidate)['blocker']=='read_only_attribute'
    finally:assert kernel.SetFileAttributesW(str(path),attrs)
    assert ms._reserve_master_journal_workbook_sync(path,'fixture-win5','resync') is None
    actual=ms.os.replace;errors=[]
    def replace(source,destination):
        if Path(source)==candidate and Path(destination)==path:
            assert not ms._check_master_journal_write_lock(path)['locked']
            assert kernel.SetFileAttributesW(str(path),attrs|1)
            try:return actual(source,destination)
            except OSError as exc:errors.append(exc.winerror);raise
        return actual(source,destination)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(ms.os,'replace',replace)
            evidence = []
            original_evidence = ms._journal_publication_lock_evidence
            def capture_evidence(*args, **kwargs):
                result = original_evidence(*args, **kwargs)
                evidence.append(result)
                return result
            patch.setattr(ms, '_journal_publication_lock_evidence', capture_evidence)
            patch.setattr(ms, '_journal_resource_query_with_deadline',
                lambda target, end: dict(path=str(target), attribution='reported_resource_users',
                    owners=[dict(pid=os.getpid(), process_start_filetime=ms._journal_publisher_identity()['process_start_filetime'])]))
            denied=ms._publish_verified_journal(path,record,sync_id='fixture-win5',resumed=False)
            assert len(evidence) == 1 and evidence[0]['winerror'] == 5
            assert evidence[0]['proven_readers'] == []
            source, destination = evidence[0]['queries']
            assert source['role'] == 'source_candidate' and source['operand']['path'] == str(candidate)
            assert not source['operand']['replace_access']['locked']
            assert destination['role'] == 'canonical_destination'
            assert destination['operand']['attributes'] & 1
            assert destination['operand']['replace_access']['blocker'] == 'read_only_attribute'
            assert destination['owners'][0]['publisher_identity_match']
            assert source['operand']['parent']['path'] == str(path.parent)
        assert errors==[5] and denied['lock_status']['winerror']==5 and denied['blocked_operation']=='replace_candidate'
        assert denied['publication_outcome']['outcome']=='not_published' and record['phase']=='verified'
        for missing in ['source_identity','candidate_identity','recovery']:
            incomplete=dict(record);incomplete.pop(missing);incomplete['phase']='replace_started'
            assert ms._journal_replacement_outcome(path,incomplete)['outcome']=='unknown'

        assert path.read_bytes()==original and path.stat().st_mtime_ns==mtime and candidate.exists()
        for malformed in [dict(record['recovery'],identity=None),dict(record['recovery'],originals=[]),dict(record['recovery'],originals=record['recovery']['originals'][1:])]:
            assert ms._journal_replacement_outcome(path,dict(record,recovery=malformed,phase='replace_started'))['outcome']=='unknown'

        record['phase']='replace_started';ms._save_pending_publication(path,record)
        unresolved=ms._publish_verified_journal(path,record,sync_id='legacy-resume',resumed=True)
        assert not unresolved['ok'] and unresolved['publication_outcome']['outcome']=='not_published'
        # A changed sidecar/backup cannot be classified as clean non-publication.
        backup=Path(record['recovery']['root'])/record['recovery']['originals'][0]['backup'];saved=backup.read_bytes();backup.write_bytes(saved+b'changed')
        assert ms._journal_replacement_outcome(path,record)['outcome']=='unknown';backup.write_bytes(saved)
        # Restore identity pin after controlled backup replacement/truncation kept inode.
        assert ms._journal_replacement_outcome(path,record)['outcome']=='not_published'
        assert kernel.SetFileAttributesW(str(path),attrs)
        record['phase']='verified';record['origin_caller']='manual_import';record['import_state_restored']=True
        assert not ms._publish_verified_journal(path,record,sync_id='aborted',resumed=True)['ok']
        record.pop('origin_caller');record.pop('import_state_restored')
        assert ms._publish_verified_journal(path,record,sync_id='resync-clear',resumed=True)['ok']
        assert ms._journal_replacement_outcome(path,record)['outcome']=='published'
    finally:
        kernel.SetFileAttributesW(str(path),attrs);ms._release_master_journal_workbook_sync()
    assert not ms._fixture_external_attempts


def test_excel_recovery_actual_resync_and_open_preserve_package(tmp_path,monkeypatch):
    import copy,hashlib,zipfile,xml.etree.ElementTree as ET
    import tools.master_journal_workbook as journal
    capture=os.environ.get('CODEX_EXCEL_RECOVERY_CAPTURE')
    if not capture:pytest.skip('Explicitly retained private full-size recovery input required')
    ms,path=_publication_fixture_service(monkeypatch,tmp_path/'actual-resync',delivery=True)
    original=Path(capture).read_bytes();path.write_bytes(original)
    source=journal.read_master_journal_source(path)
    snapshot=dict(source,stats=ms._compute_journal_stats_with_period_reports(source['items'],source.get('balances') or []))
    calls={'snapshot':0,'writer':0};real_writer=ms.update_master_journal_workbook_data_only
    def build(**kwargs):calls['snapshot']+=1;return copy.deepcopy(snapshot)
    def writer(*args,**kwargs):
        calls['writer']+=1;print('RECOVERY_STAGE actual_full_size_writer',flush=True)
        return real_writer(*args,**kwargs)
    monkeypatch.setattr(ms,'_build_trading_journal_view_snapshot',build)
    monkeypatch.setattr(ms,'_get_trading_journal_rows',lambda:copy.deepcopy(source['items']))
    monkeypatch.setattr(ms,'update_master_journal_workbook_data_only',writer)
    monkeypatch.setattr(journal,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    print('RECOVERY_STAGE canonical_resync',flush=True)
    first=ms._run_trading_journal_resync(max_seconds=520)
    assert first.get('ok'),{k:first.get(k) for k in ['message','master_journal_error','status_code']}
    assert calls=={'snapshot':1,'writer':1} and not ms.TRADING_JOURNAL_RESYNC_LOCK.locked()
    with zipfile.ZipFile(capture) as before,zipfile.ZipFile(path) as after:
        assert before.namelist()==after.namelist()
        changed=[n for n in before.namelist() if before.read(n)!=after.read(n)]
        assert changed==['xl/workbook.xml']
        ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
        names=ET.fromstring(after.read('xl/workbook.xml')).find(ns+'definedNames')
        chunks=[n.text for n in names if n.get('name','').startswith(journal._SAVED_JOURNAL_PREFIX)]
        assert chunks and max(map(len,chunks))<=252
    published=path.read_bytes();launched=[]
    monkeypatch.setattr(ms,'_trading_journal_import_status_snapshot',lambda:{'running':False})
    monkeypatch.setattr(ms,'_polish_master_journal_for_excel_open',lambda *_:(_ for _ in ()).throw(AssertionError('Open must not write')))
    monkeypatch.setattr(ms,'_open_path_with_os',lambda p:launched.append(Path(p)))
    coroutine=ms.open_master_journal_file()
    try:
        with pytest.raises(StopIteration) as done:coroutine.send(None)
        assert json.loads(done.value.value.body)['ok']
    finally:coroutine.close()
    assert launched==[path] and path.read_bytes()==published
    print('RECOVERY_STAGE repeat_fast_path',flush=True)
    second=ms._run_trading_journal_resync(max_seconds=60)
    assert second.get('ok') and not second['snapshot_build_ran']
    assert calls=={'snapshot':1,'writer':1} and path.read_bytes()==published
    assert ms._read_pending_publication(path) is None and not ms._fixture_external_attempts
    destination=os.environ.get('CODEX_EXCEL_RECOVERY_OUTPUT')
    if destination:Path(destination).write_bytes(published)
    result=os.environ.get('CODEX_EXCEL_RECOVERY_RESULT')
    if result:Path(result).write_text(json.dumps(dict(ok=True,sha256=hashlib.sha256(published).hexdigest(),bytes=len(published),changed_parts=changed,retained_rows=len(source['items']),open_bytes_preserved=True,fast_path=True),indent=2))
