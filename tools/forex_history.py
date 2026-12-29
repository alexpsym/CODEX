"""Read-only whole-history input to the existing FOREX reconciliation workflow."""
import hashlib
import re
from collections import defaultdict
from io import BytesIO

from tools import master_journal_workbook as journal


def history_map(workbook, root, state):
    payload = workbook.read_bytes()
    book = journal.load_workbook(BytesIO(payload))
    try:
        sheet = book[journal.TRADE_LOG_SHEET]
        _, positions, headers, _ = journal._saved_journal_map(book)
        columns = headers[sheet.title]
        trades = []
        errors = []
        claims = defaultdict(list)
        for key, claim in state.items():
            if journal._trade_number_ordinal(claim.get("trade_number"), "F") is None:
                continue
            if claim.get("status") == "ready":
                claims[claim.get("row_id")].append(key)
            elif not str(claim.get("status")).startswith("retired_"):
                errors.append(f"Outstanding claim {key} {claim.get('trade_number')}")
        for rid, row in positions[sheet.title].items():
            def field(name):
                return sheet.cell(row, columns[name]).value

            if str(field("Row Type")).lower() != "trade":
                continue
            number = field("Trade Number")
            test = journal._saved_test_flag(field("Test"))
            if test is True:
                if journal._trade_number_ordinal(number, "F") is not None:
                    errors.append(f"Numbered Test at row {row}")
                continue
            if journal._trade_number_ordinal(number, "F") is None:
                if journal._trade_number_ordinal(number, "C") is None:
                    errors.append(f"Unclassified genuine trade at row {row}")
                continue
            opened = journal._as_datetime(field("Open Time"))
            if opened is None or test is not False:
                raise ValueError(f"Check Open Time and Test at row {row}")
            link = sheet.cell(row, columns["Trade Number"]).hyperlink
            trades.append(dict(identity=rid, old=number, opened=opened.isoformat(),
                               account=field("Account"), symbol=field("Symbol"),
                               link=link.target if link else None, claims=claims.get(rid, [])))
        trades.sort(key=lambda t: (t["opened"], t["identity"]))
        index = journal._trade_folder_index(root, "F")
        sources = set()
        seen = set()
        for rank, trade in enumerate(trades, 1):
            old = trade["old"]
            if old in seen:
                errors.append(f"Duplicate {old}")
            seen.add(old)
            new = f"F{rank}"
            trade.update(new=new, source=None, target=None, new_link=None)
            link = trade["link"]
            if not link:
                if index.get(old) or any(not state[k].get("history_legacy")
                                         or state[k].get("folder") for k in trade["claims"]):
                    errors.append(f"{old} needs ownership verification")
                continue
            path = journal._forex_path_from_link(link, workbook)
            match = re.match(r"^F0*(\d+)(?!\d)", path.name)
            if (not match or int(match[1]) != int(old[1:]) or path not in index.get(old, [])
                    or not path.is_relative_to(root) or path in sources):
                errors.append(f"{old} invalid or shared link {path}")
                continue
            sources.add(path)
            target = path.with_name(new + path.name[match.end():]) if old != new else path
            trade.update(source=str(path), target=str(target),
                         new_link=journal._forex_renumbered_link(link, target) if old != new else link)
        for t in trades:
            for occupant in index.get(t["new"], []):
                if occupant not in sources and not any(parent in sources for parent in occupant.parents):
                    errors.append(f"{t['new']} unlinked occupant {occupant}")
        return dict(sha256=hashlib.sha256(payload).hexdigest(), trades=trades,
                    errors=errors, unmatched_claims=sorted(set(claims) - {t['identity'] for t in trades}))
    finally:
        book.close()


def history_plan(workbook, root, state):
    """Plan only. Pin legacy folders by unique saved relationship plus full inventory."""
    from pathlib import Path
    import json

    journal._TRADE_FOLDER_INDEX_CACHE.clear()
    report = history_map(workbook, root, state)
    if report["errors"] or report["unmatched_claims"]:
        raise ValueError(str(report["errors"] + report["unmatched_claims"]))
    changes, edits, moves, final = {}, {}, [], []
    for row in report["trades"]:
        rid, old, new = row["identity"], row["old"], row["new"]
        if len(row["claims"]) > 1:
            raise ValueError(f"Multiple allocations for {old}")
        key = next(iter(row["claims"]), "history:" + hashlib.sha256(rid.encode()).hexdigest())
        scope = ["master_journal", row["account"].lower(), "", "forex", row["symbol"]]
        before = state.get(key)
        if before is not None:
            if before.get("history_legacy") and before.get("history_link") != row["link"]:
                raise ValueError(f"Legacy hyperlink changed for {old}")
            bound = journal._trade_folder_scope(before["scope"])
            if (before["row_id"] != rid or before["trade_number"] != old
                    or before["folder"] != (row["source"] or "") or bound[1] != scope[1]
                    or bound[4] != scope[4] or before["root"] != str(root)):
                raise ValueError(f"Conflicting allocation for {old}")
        prior = before or dict(row_id=rid, trade_number=old, folder=row["source"] or "",
                               scope=scope, identities=[], root=str(root), status="ready",
                               history_legacy=True, history_link=row["link"], owner=None)
        after = dict(prior, trade_number=new, history_link=row["new_link"], folder=row["target"] or "",
                     forex_previous_numbers=sorted(set(prior.get("forex_previous_numbers", [])) | {old}))
        if old != new:
            edits[rid] = dict(old_number=old, new_number=new, old_link=row["link"], new_link=row["new_link"])
        if row["source"]:
            source = Path(row["source"])
            if not prior.get("history_legacy") and not prior.get("owner"):
                raise ValueError(f"Allocation lacks a marker owner: {old}")
            inventory = journal._forex_folder_inventory(source, prior["owner"])
            if old != new:
                stage = source.with_name(".forex-stage-" + hashlib.sha256(rid.encode()).hexdigest())
                if stage.exists() or (Path(row["target"]).exists() and row["target"] not in {x["source"] for x in report["trades"]}):
                    raise ValueError(f"Occupied staging or destination for {old}")
                moves.append(dict(source=str(source), target=str(stage), inventory=inventory, owner=prior["owner"]))
                final.append(dict(source=str(stage), target=row["target"], inventory=inventory, owner=prior["owner"]))
        changes[key] = dict(before=prior, after=after, initial=before)
    report["allocation_sha256"] = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    report["inventory_sha256"] = hashlib.sha256(json.dumps(moves, sort_keys=True).encode()).hexdigest()
    report["mapping_hash"] = hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()
    if not edits:
        return report, None
    return report, dict(root=str(root), changes=changes, edits=edits, test_ids=[], moves=moves + final,
                        history=True, allocation_hash=journal.hashlib.sha256(json.dumps(
                            state, sort_keys=True).encode()).hexdigest())


def reviewed_plan(path, approval):
    """Reconstruct from canonical inputs; never trust move operands from a report."""
    mapping, sep, package = approval.partition(":")
    if not sep or not re.fullmatch("[0-9a-f]{64}", package):
        raise ValueError("Supply the reviewed mapping and Excel-checked package hashes")
    root, _ = journal._select_trade_chart_root("F", None)
    if not root or not root.is_dir():
        raise ValueError("No local FOREX chart root")
    with journal._trade_allocation_lock(timeout_seconds=5):
        journal._forex_reconciliation_guard()
        report, plan = history_plan(path, root, journal._load_trade_allocations())
        if plan is None:
            return None
        if report["mapping_hash"] != mapping:
            raise ValueError("Saved journal, root or mapping changed; review a new history preview")
        plan["reviewed_package"] = package
        return plan


def stage_verified_source(path, candidate, expected_hash, snapshot):
    """Exclusive maintenance copy. Only a clean, verified saved journal qualifies."""
    if not __debug__:
        raise ValueError("Workbook package audits require normal Python assertions")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_hash:
        raise ValueError("Journal changed before history review")
    verdict = journal.verify_saved_journal_workbook(path, expected_snapshot=snapshot)
    if not verdict or not verdict.get("ok"):
        raise ValueError(f"Finish ordinary Resync before renumbering and review again: {verdict}")
    journal._forex_owned_path(candidate)
    with candidate.open("xb") as handle:
        try:
            handle.write(data)
            handle.flush()
            journal.os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            candidate.unlink(missing_ok=True)
            raise


def main():
    import argparse
    import json
    from render import master_service as service

    parser = argparse.ArgumentParser(description=__doc__)
    from pathlib import Path

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--approve", help="Reviewed mapping_hash:excel_sha256")
    mode.add_argument("--candidate", type=Path, help="New isolated .xlsx for Excel review")
    args = parser.parse_args()
    path = service._master_journal_path()
    if service.APP_PROFILE != "local" or journal.os.name != "nt":
        parser.error("Local Windows only")
    if not args.approve:
        root, _ = journal._select_trade_chart_root("F", None)
        with journal._trade_allocation_lock(timeout_seconds=5):
            journal._forex_reconciliation_guard()
            report, plan = history_plan(path, root, journal._load_trade_allocations())
        if plan and args.candidate:
            isolated = args.candidate.absolute()
            if isolated.suffix.lower() != ".xlsx" or isolated.parent == path.parent:
                parser.error("Choose a fresh private .xlsx outside the journal directory")
            stage_verified_source(path, isolated, report["sha256"], None)
            journal._patch_forex_reconciliation_candidate(isolated, plan)
            report["excel_sha256"] = hashlib.sha256(isolated.read_bytes()).hexdigest()
        print(json.dumps(report, indent=2))
        return
    if not reviewed_plan(path, args.approve):
        print("Chronology already current")
        return
    service._FOREX_HISTORY_APPROVAL.set(args.approve)
    result = service._run_trading_journal_resync(force_full=True, max_seconds=7200)
    print(json.dumps(result, default=str))
    if not result.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
