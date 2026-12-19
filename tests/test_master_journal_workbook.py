from pathlib import Path, PurePosixPath
from collections import defaultdict
from copy import copy, deepcopy
from datetime import date, datetime
import calendar
import hashlib
from html import unescape
import json
import posixpath
import shutil
import re
import subprocess
import zipfile
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.views import Selection
import pytest
import tools.master_journal_workbook as mjw
from tools.master_journal_workbook import build_master_journal_workbook, read_master_journal_manual_overrides, read_master_journal_source, update_master_journal_workbook_data_only, SHEET_ORDER, STATS1_SHEET, STATS2_SHEET, SYMBOLS_SHEET, TARGET_R_METADATA_SHEET, TRADE_LOG_HEADERS, TRADE_LOG_HEADERS_V1, OLD_TRADE_LOG_HEADERS, PRE_MOVE_TRADE_LOG_HEADERS, MOVE_TO_FIELD_MAP, TRADE_LOG_HEADER_ROWS, TRADE_LOG_DATA_START_ROW, TRADE_LOG_DATA_ROW_HEIGHT, TRADE_LOG_FILTER_HEADER_ROW, TRADE_NUMBER_HEADER, STOP_RECOMMENDATION_HEADER, TARGET_RECOMMENDATION_HEADER, TARGET_RECOMMENDATION_INSUFFICIENT, REPORT_YEARLY_SHEET, REPORT_METRIC_LABELS, INSTRUMENT_AVERAGES_HEADERS, INSTRUMENT_AVERAGES_GROUP_HEADER_ROW, INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, INSTRUMENT_AVERAGES_DATA_START_ROW, DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL, DASHBOARD_MOVE_TO_PROFIT_LABEL, PROFIT_FILL, LOSS_FILL, DURATION_NUMBER_FORMAT, adaptive_percent_number_format, adaptive_number_format, resolve_trade_folder_link, expected_report_sheet_names, _apply_trade_number_hyperlinks, _ensure_trade_log_schema, _ensure_instrument_averages_schema, _ensure_symbols_freeze_panes, _ensure_pnl_calendar_freeze_panes, _repair_trade_log_move_to_durations, _trade_log_header_map, _instrument_averages_header_map, _result_percentage_totals_by_market
from tools.master_journal_workbook import _format_duration_display, _parse_duration_text, _repair_legacy_duration_number_formats, _populate_symbols_metrics_preserving_layout, _repair_symbols_header_merges_preserving_layout
from tools.master_journal_workbook import RECOMMENDATION_TRADE_LOG_HEADERS, _trade_log_three_row_header_values_for
from tools.master_journal_workbook import _ensure_report_sheets, _period_drawdown_metrics, _sanitize_recommendation_text
from tools.master_journal_workbook import _dedupe_monthly_aud_reval_rows
from tools.master_journal_workbook import IncrementalWorkbookUpdateNotEligible, update_master_journal_workbook_incremental
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter, range_boundaries


def _symbol_order_fixture(path, names, classes=None):
    wb = Workbook(); ws = wb.active; ws.title = 'SYMBOLS'
    ws.append(['Symbol','Class','Manual','Formula'])
    for i,name in enumerate(names,2):
        ws.append([name,(classes or {}).get(name,'CRYPTO'),'custom:'+name,f'=C{i}'])
        for cell in ws[i]:
            cell.font = Font(name='Arial',size=12)
            cell.border = Border(bottom=Side(style='thin'))
            cell.alignment = Alignment(horizontal='center')
            cell.protection = copy(ws['A1'].protection)
        ws.cell(i,1).fill = PatternFill('solid',fgColor='CCCCCC')
        ws.row_dimensions[i].height = 21
    ws.freeze_panes = 'C2'; ws.auto_filter.ref = f'A1:D{len(names)+1}'
    wb.create_sheet('Other')['A1'] = "='SYMBOLS'!C2"
    wb.save(path); wb.close()


def test_symbols_order_insert_group_and_complete_style(tmp_path):
    source=tmp_path/'source.xlsx'; candidate=tmp_path/'candidate.xlsx'
    names=['ZUSDT','AUSDT','MUSDT','USDJPY','AUDUSD']
    _symbol_order_fixture(source,names,{'USDJPY':'FX','AUDUSD':'FX'})
    result=mjw.prepare_symbols_order_package(source,candidate)
    wb=load_workbook(candidate);ws=wb['SYMBOLS']
    assert [ws.cell(r,1).value for r in range(2,7)] == ['AUSDT','MUSDT','ZUSDT','AUDUSD','USDJPY']
    assert result['grouped']
    for row in range(2,7):
        assert ws.cell(row,3).value == 'custom:'+ws.cell(row,1).value
        assert ws.cell(row,4).value == f'=C{row}'
        assert ws.row_dimensions[row].height == 21
        assert all(c.font.name=='Arial' and c.border.bottom.style=='thin' and c.alignment.horizontal=='center' for c in ws[row])
    assert wb['Other']['A1'].value == "='SYMBOLS'!C4"
    wb.close()
    # Exercise the canonical import copier with unsorted unseen records and a
    # partial snapshot. Manual/zero-trade identities must not be cleared.
    wb=load_workbook(candidate);ws=wb['SYMBOLS']
    incoming=Workbook();src=incoming.active;src.append(['Symbol','Class','Trades'])
    for symbol in ['ZZUSDT','0USDT','HUSDT']:
        src.append([symbol,'CRYPTO',0])
        for c in src[src.max_row]:
            c.font=Font(name='Arial',size=12);c.border=Border(bottom=Side(style='thin'))
            c.alignment=Alignment(horizontal='center')
    mjw._copy_instrument_rows_header_aware(src,ws,preserve_existing_layout=True,diagnostics={})
    assert {ws.cell(r,1).value for r in range(2,ws.max_row+1)}==set(names+['ZZUSDT','0USDT','HUSDT'])
    for row in range(7,10):
        assert all(c.font.name=='Arial' and c.border.bottom.style=='thin' for c in ws[row])
    unordered=tmp_path/'unordered.xlsx';wb.save(unordered);wb.close();incoming.close()
    ordered=tmp_path/'ordered.xlsx';mjw.prepare_symbols_order_package(unordered,ordered,group_order=['CRYPTO','FX'])
    wb=load_workbook(ordered);ws=wb['SYMBOLS']
    assert [ws.cell(r,1).value for r in range(2,10)]==['0USDT','AUSDT','HUSDT','MUSDT','ZUSDT','ZZUSDT','AUDUSD','USDJPY']
    wb.close()


def test_symbols_order_repair_package_annotations_and_rejection(tmp_path,monkeypatch):
    source=tmp_path/'source.xlsx'; candidate=tmp_path/'candidate.xlsx'
    names=['ZUSDT','LUMIAUSDT','QUSDT','TREEUSDT','WETUSDT','DOODUSDT','BTWUSDT']
    _symbol_order_fixture(source,names)
    wb=load_workbook(source);ws=wb['SYMBOLS']
    ws['C3'].comment=Comment('keep','author'); ws['C3'].hyperlink='https://example.com/manual'
    for col,header in enumerate(['Net R Multiple','Net P/L %','Avg P/L %','Trades'],5):ws.cell(1,col,header)
    for row in range(2,9):
        for col in range(5,9):
            ws.cell(row,col,([1,0,-1,2,-2,0,3][row-2] if col<8 else 0))
            ws.cell(row,col)._style=copy(ws['C2']._style)
        for col in range(5,8):mjw._apply_sign_based_full_cell_fill(ws.cell(row,col))
    for row in range(3,9):
        for cell in ws[row]: cell._style=None
        ws.row_dimensions[row].height=None
    ws['C4'].font=Font(name='Courier New',bold=True)
    ws['C4'].border=Border(bottom=Side(style='double'))
    ws.auto_filter.ref='A1:H8';ws.auto_filter.add_filter_column(0,['LUMIAUSDT'])
    wb['Other'].merge_cells('B2:C3')
    from openpyxl.chart import BarChart,Reference
    chart=BarChart();chart.add_data(Reference(ws,min_col=3,min_row=2,max_row=8));wb['Other'].add_chart(chart,'F2')
    wb.save(source);wb.close()
    # Supply an actual cached string result without a workbook recalculation.
    with zipfile.ZipFile(source) as package:
        payloads={i.filename:package.read(i.filename) for i in package.infolist()}
        infos=[copy(i) for i in package.infolist()]
    ns='{'+mjw._SPREADSHEETML_NAMESPACE+'}'
    doc=ET.fromstring(payloads['xl/worksheets/sheet1.xml'])
    for c in doc.iter(ns+'c'):
        if c.find(ns+'f') is not None:
            c.set('t','str');c.find(ns+'v').text='custom:'+names[int(re.search(r'\d+',c.get('r'))[0])-2]
    payloads['xl/worksheets/sheet1.xml']=ET.tostring(doc)
    with zipfile.ZipFile(source,'w') as package:
        for info in infos:package.writestr(info,payloads[info.filename])
    original=source.read_bytes()
    result=mjw.prepare_symbols_order_package(source,candidate,repair_generated=True,repair_symbols=names[1:])
    assert source.read_bytes()==original and result['style_repairs']
    wb=load_workbook(candidate);ws=wb['SYMBOLS']; symbols=[ws.cell(r,1).value for r in range(2,9)]
    assert symbols==sorted(names)
    row=symbols.index('LUMIAUSDT')+2
    assert ws.cell(row,3).comment.text=='keep'
    assert ws.cell(row,3).hyperlink.target=='https://example.com/manual'
    assert ws.freeze_panes=='C2' and ws.auto_filter.ref=='A1:H8'
    assert ws.auto_filter.filterColumn[0].filters.filter==['LUMIAUSDT']
    assert str(next(iter(wb['Other'].merged_cells.ranges)))=='B2:C3'
    for r in range(2,9):
        assert ws.cell(r,1).font.name=='Arial' and ws.cell(r,1).fill.fgColor.rgb=='00CCCCCC'
        assert ws.cell(r,4).value==f'=C{r}'
        for col in range(5,8):
            value=ws.cell(r,col).value
            expected=PROFIT_FILL if value>0 else LOSS_FILL if value<0 else None
            assert (mjw._cell_fill_rgb(ws.cell(r,col)) if ws.cell(r,col).fill.fill_type else None)==expected
    authored=symbols.index('QUSDT')+2
    assert ws.cell(authored,3).font.name=='Courier New' and ws.cell(authored,3).border.bottom.style=='double'
    wb.close()
    values=load_workbook(candidate,data_only=True)
    for r in range(2,9):assert values['SYMBOLS'].cell(r,4).value=='custom:'+values['SYMBOLS'].cell(r,1).value
    values.close()
    with zipfile.ZipFile(source) as a,zipfile.ZipFile(candidate) as b:
        for name in a.namelist():
            if name not in result['changed_parts']:assert a.read(name)==b.read(name)
    duplicate=tmp_path/'duplicate.xlsx';_symbol_order_fixture(duplicate,['A','A'])
    rejected=tmp_path/'rejected.xlsx'
    with pytest.raises(ValueError,match='duplicate'):mjw.prepare_symbols_order_package(duplicate,rejected)
    assert not rejected.exists()
    concurrent=tmp_path/'concurrent.xlsx';concurrent.write_bytes(original)
    prepare=mjw.prepare_symbols_order_package
    def changed(*args,**kwargs):
        result=prepare(*args,**kwargs);concurrent.write_bytes(original+b'concurrent');return result
    monkeypatch.setattr(mjw,'prepare_symbols_order_package',changed)
    with pytest.raises(RuntimeError,match='source changed'):mjw._order_symbols_candidate(concurrent)
    assert concurrent.read_bytes()==original+b'concurrent'


def test_monthly_aud_background_generation_incremental_and_preservation(tmp_path,monkeypatch):
    snapshot=sample_snapshot()
    monthly=[]
    for month,pnl in [('2026-08',2.5),('2026-09',-3.5),('2026-10',0.0)]:
        monthly.append(dict(id='monthly_aud_reval:bybit_live:'+month,row_type='monthly_aud_reval',
            symbol='MONTHLY AUD P/L',account='BYBIT',account_label='BYBIT',currency='AUD',
            net_pnl=pnl,profit=pnl,open_time=month+'-28T00:00:00Z',close_time=month+'-28T00:00:00Z',
            source='bybit_monthly_aud_reval',is_test_trade=False))
    snapshot['items'].extend(monthly)
    path=tmp_path/'generated.xlsx'
    mjw.build_master_journal_workbook(snapshot,path,publish_recommendation_assets=False)
    def check(path):
        wb=load_workbook(path);ws=wb['Trade Log'];headers=mjw._trade_log_header_map(ws)
        found=[]
        for row in range(mjw._trade_log_data_start_row(ws),ws.max_row+1):
            if mjw._trade_log_monthly_aud_row(ws,row,headers):
                found.append(row)
                assert all(not ws.cell(row,c).fill.fill_type or mjw._cell_fill_rgb(ws.cell(row,c))=='FFFFFF'
                           for c in range(1,max(headers.values())+1))
        assert len(found)==3
        # The generated conditional rules explicitly require trade row type.
        generated=[r for key,rules in ws.conditional_formatting._cf_rules.items() for r in rules
                   if mjw._is_generated_trade_log_win_loss_row_rule(r,str(key.sqref))]
        assert len(generated)==2 and all('="trade"' in r.formula[0] for r in generated)
        wb.close()
    check(path)
    # Incremental writing must clear a stale copied trade fill on the updated monthly identity.
    wb=load_workbook(path);ws=wb['Trade Log'];headers=mjw._trade_log_header_map(ws)
    for row in range(mjw._trade_log_data_start_row(ws),ws.max_row+1):
        if mjw._trade_log_monthly_aud_row(ws,row,headers):
            for c in range(1,max(headers.values())+1):ws.cell(row,c).fill=PatternFill('solid',fgColor=LOSS_FILL)
    wb.save(path);wb.close()
    monkeypatch.setattr(mjw,'assign_trade_numbers_and_create_folders',lambda *a,**k:{'ok':True})
    monkeypatch.setattr(mjw,'resolve_trade_folder_link',lambda *a,**k:(None,'offline fixture'))
    mjw.update_master_journal_workbook_incremental(path,monthly)
    check(path)
    result=mjw.update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,publish_recommendation_assets=False)
    assert result['ok'];check(Path(result['candidate_path']))
    # Shared generator protects ordinary wins/losses and Test blue, and avoids loose label matches.
    wb=load_workbook(path);ws=wb['Trade Log'];headers=mjw._trade_log_header_map(ws)
    base=ws.max_row+1
    for offset,(pnl,test) in enumerate([(1,'No'),(-1,'No'),(1,'Yes')]):
        row=base+offset
        for header,value in [('Row Type','trade'),('Row ID','ordinary:'+str(offset)),('Symbol','MONTHLY AUD P/L'),
                             ('Account','BYBIT'),('Net P/L',pnl),('Test',test)]:ws.cell(row,headers[header],value)
    mjw._apply_trade_log_win_loss_direct_row_fills_for_rows(ws,range(base,base+3))
    assert [mjw._cell_fill_rgb(ws.cell(base+i,1)) for i in range(3)]==[PROFIT_FILL,LOSS_FILL,mjw.TEST_TRADE_FILL]
    wb.close()


def test_monthly_aud_combined_package_preserves_values_and_styles(tmp_path):
    source=tmp_path/'source.xlsx';_symbol_order_fixture(source,['ZUSDT','BTWUSDT','DOODUSDT'])
    wb=load_workbook(source);ws=wb.create_sheet('Trade Log')
    for values in mjw._trade_log_three_row_header_values():ws.append(values)
    headers=mjw._trade_log_header_map(ws)
    for offset,pnl in enumerate([1,-1,0]):
        row=mjw._trade_log_data_start_row(ws)+offset;month='2026-'+str(8+offset).zfill(2)
        for h,v in [('Row ID','monthly_aud_reval:bybit_live:'+month),('Row Type','monthly_aud_reval'),
                    ('Symbol','MONTHLY AUD P/L'),('Account','BYBIT'),('Net P/L',pnl),('Test','No')]:ws.cell(row,headers[h],v)
        for c in range(1,max(headers.values())+1):
            cell=ws.cell(row,c);cell.fill=PatternFill('solid',fgColor=PROFIT_FILL if pnl>=0 else LOSS_FILL)
            cell.font=Font(name='Arial',italic=True);cell.border=Border(bottom=Side(style='double'))
        ws.cell(row,headers['Net P/L']).number_format='0.0000'
    mjw._apply_trade_log_win_loss_row_formatting(ws)
    # A legacy generated value rule must be carved off monthly rows only.
    mjw._profit_loss_rules(ws,f'O4:Q9')
    ws['AZ4']='=1+2';ws['AZ4'].comment=Comment('retain','tester');ws.freeze_panes='G4'
    wb.save(source);wb.close()
    ordered=tmp_path/'ordered.xlsx';mjw.prepare_symbols_order_package(source,ordered)
    candidate=tmp_path/'candidate.xlsx';report=mjw.prepare_monthly_aud_background_package(ordered,candidate)
    assert len(report['monthly_rows'])==3 and report['style_changes'] and report['conditional_format_changes']
    before=load_workbook(ordered);after=load_workbook(candidate)
    for row in report['monthly_rows']:
        for c in range(1,max(headers.values())+1):
            a,b=before['Trade Log'].cell(row,c),after['Trade Log'].cell(row,c)
            assert a.value==b.value and copy(a.font)==copy(b.font) and copy(a.border)==copy(b.border)
            assert a.number_format==b.number_format and b.fill.fill_type is None
    assert after['Trade Log']['AZ4'].value=='=1+2' and after['Trade Log']['AZ4'].comment.text=='retain'
    assert after['Trade Log'].freeze_panes=='G4'
    before.close();after.close()
    repeated=tmp_path/'repeated.xlsx';again=mjw.prepare_monthly_aud_background_package(candidate,repeated)
    assert not again['style_changes'] and not again['conditional_format_changes'] and again['styles_appended']==0
    with zipfile.ZipFile(candidate) as a,zipfile.ZipFile(repeated) as b:
        assert all(a.read(n)==b.read(n) for n in a.namelist())


def test_symbols_order_second_update_and_final_wrapper(tmp_path,monkeypatch):
    source=tmp_path/'source.xlsx';_symbol_order_fixture(source,['ZUSDT','AUSDT'])
    first=tmp_path/'first.xlsx';mjw.prepare_symbols_order_package(source,first,repair_generated=True)
    # Final exported wrapper must invoke the canonical package step on its candidate.
    monkeypatch.setattr(mjw,'_counter_update',lambda *a,**k:{'ok':True,'candidate_path':str(first),'diagnostics':{}})
    monkeypatch.setattr(mjw,'_refresh_counter_trend_package',lambda *a,**k:{})
    result=mjw.update_master_journal_workbook_data_only(first,{})
    assert result['diagnostics']['symbols_order']['row_map']=={2:2,3:3}
    incoming=tmp_path/'incoming.xlsx';_symbol_order_fixture(incoming,['MUSDT'])
    wb=load_workbook(first);src=load_workbook(incoming)
    mjw._copy_instrument_rows_header_aware(src['SYMBOLS'],wb['SYMBOLS'],preserve_existing_layout=True,diagnostics={})
    unordered=tmp_path/'unordered.xlsx';wb.save(unordered);wb.close();src.close()
    monkeypatch.setattr(mjw,'_counter_update',lambda *a,**k:{'ok':True,'candidate_path':str(unordered),'diagnostics':{}})
    mjw.update_master_journal_workbook_data_only(first,{})
    second=unordered
    third=tmp_path/'third.xlsx';mjw.prepare_symbols_order_package(second,third,repair_generated=True)
    with zipfile.ZipFile(second) as a,zipfile.ZipFile(third) as b:
        assert a.read('xl/styles.xml')==b.read('xl/styles.xml')
        assert a.read('xl/worksheets/sheet1.xml')==b.read('xl/worksheets/sheet1.xml')
    wb=load_workbook(third);assert [wb['SYMBOLS'].cell(r,1).value for r in range(2,5)]==['AUSDT','MUSDT','ZUSDT'];wb.close()


def test_pepperstone_timestamp_package_repair_preserves_workbook_and_is_atomic(tmp_path, monkeypatch):
    wb = Workbook(); ws = wb.active; ws.title = "Trade Log"
    headers = {header:index for index,header in enumerate(TRADE_LOG_HEADERS,1)}
    for header,col in headers.items():
        ws.cell(1,col,header)
    values = {"Row ID":"pepperstone:native:1","Open Time":datetime(2026,9,1,9),
              "Close Time":datetime(2026,9,1,10),"Account":"PEPPERSTONE DEMO",
              "Symbol":"USDCHF","Side":"SELL","Qty":0.12,"Entry Price":0.82472,
              "Exit Price":0.82512,"Net P/L":-9.18,"Notes":"keep note"}
    for header,value in values.items():
        if header in headers: ws.cell(8,headers[header],value)
    duration_header=next(h for h in headers if h.startswith('Trade Duration'))
    ws.cell(8,headers[duration_header],'1H')
    ws.cell(8,1,'F1169'); ws.cell(8,1).hyperlink='file:///original/destination'
    ws.cell(8,1).font=Font(name='Calibri',size=11,color='0000FF',underline='single')
    ws.cell(8,1).comment=Comment('annotation','tester')
    ws.freeze_panes='G8'; ws.auto_filter.ref='A7:AZ8'; ws.row_dimensions[8].height=25
    ws.column_dimensions['B'].width=22
    other=wb.create_sheet('Unrelated');other['A1']='=1+2';other.merge_cells('B2:C3')
    report=wb.create_sheet('YEARLY REPORT'); report['J82']='0.047% - EURGBP 2026-10-15'
    path=tmp_path/'journal.xlsx';wb.save(path);wb.close()
    original=path.read_bytes(); digest=hashlib.sha256(original).hexdigest()
    updates=[{'id':'pepperstone:native:1','before':{'open_time':'2026-09-01T09:00:00','close_time':'2026-09-01T10:00:00'},
              'after':{'open_time':'2026-09-01T16:00:00+10:00','close_time':'2026-09-01T18:00:00+10:00'},
              'duration_changed':True,'duration_seconds':7200}]
    candidate=tmp_path/'candidate.xlsx'
    dependency={'sheet':'YEARLY REPORT','coordinate':'J82','before':'0.047% - EURGBP 2026-10-15',
                'after':'0.047% - EURGBP 2026-10-16','source_row_id':'pepperstone:native:1'}
    result=mjw.prepare_pepperstone_timestamp_package(path,candidate,updates,expected_sha256=digest,dependent_cells=[dependency])
    assert path.read_bytes() == original and len(result['changed_cells']) == 3
    with zipfile.ZipFile(path) as before,zipfile.ZipFile(candidate) as after:
        assert before.namelist() == after.namelist()
        for name in before.namelist():
            if name not in {result['part'],mjw._worksheet_ooxml_part_name(before,'YEARLY REPORT')}:assert before.read(name) == after.read(name)
        def masked(payload):
            for coord in result['changed_cells']:
                payload=re.sub(rb'<c\b[^>]*\br="'+coord.encode()+rb'"[^>]*>.*?</c>',b'<approved/>',payload,flags=re.S)
            return payload
        assert masked(before.read(result['part'])) == masked(after.read(result['part']))
    reloaded=load_workbook(candidate);sheet=reloaded['Trade Log']
    assert sheet.cell(8,headers['Open Time']).value == datetime(2026,9,1,16)
    assert sheet.cell(8,headers['Close Time']).value == datetime(2026,9,1,18)
    assert sheet.cell(8,headers[duration_header]).value == mjw._format_duration_display(7200)
    assert sheet.cell(8,1).hyperlink.target == 'file:///original/destination'
    assert sheet.cell(8,1).font.color.rgb == '000000FF' and sheet.cell(8,1).font.underline == 'single'
    assert reloaded['YEARLY REPORT']['J82'].value == dependency['after']
    reloaded.close()
    second=deepcopy(updates);second[0]['before']=second[0]['after']
    second[0]['duration_changed']=False
    assert mjw.prepare_pepperstone_timestamp_package(candidate,tmp_path/'noop.xlsx',second,
        expected_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest())['noop']
    assert not (tmp_path/'noop.xlsx').exists()
    monkeypatch.setattr(mjw,'_validate_pepperstone_timestamp_package',lambda *_a: (_ for _ in ()).throw(ValueError('rejected')))
    with pytest.raises(ValueError,match='rejected'):
        mjw.prepare_pepperstone_timestamp_package(path,tmp_path/'rejected.xlsx',updates,expected_sha256=digest)
    assert path.read_bytes() == original


_PRECISION_PRICE_FIELDS = {
    "Entry Price": "entry_price", "Exit Price": "exit_price",
    "Stop Loss Price": "stop_loss", "Target Price": "take_profit",
    "Move to Break Even Trigger Price": "move_to_break_even_trigger_price",
    "Move to Profit Trigger Price": "move_to_profit_trigger_price",
}


def _assert_recorded_price_display(cell):
    from decimal import Decimal

    fmt = cell.number_format
    assert "%" not in fmt
    value = Decimal(str(cell.value))
    if abs(value) >= Decimal("1e-30") and abs(value) < Decimal("1e31") or not value:
        assert re.fullmatch(r"0(?:\.0+)?", fmt), (cell.coordinate, value, fmt)
        places = len(fmt.partition(".")[2])
        assert value == value.quantize(Decimal(1).scaleb(-places)), (value, fmt)
        if places:
            assert format(value, f".{places}f")[-1] != "0"
    else:
        assert "E+00" in fmt
        assert len(fmt.split("E")[0].replace(".", "")) >= 15


def test_trade_log_price_formats_preserve_crypto_and_forex_precision(tmp_path: Path):
    from decimal import Decimal

    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for col, header in enumerate(TRADE_LOG_HEADERS, 1):
        ws.cell(1, col, header)
    values = (0.16621, 1.1626, 0.018264973, 81541.6, 0, -0.16621, 1.23456789e-40)
    for offset, value in enumerate(values):
        row = TRADE_LOG_DATA_START_ROW + offset
        for header in _PRECISION_PRICE_FIELDS:
            ws.cell(row, _header_col(ws, header), value)
        ws.cell(row, _header_col(ws, "Symbol"), ("LUMIAUSDT", "EURUSD")[offset % 2])
        ws.cell(row, _header_col(ws, "Qty"), 0.018264973)
        ws.cell(row, _header_col(ws, "Profit %"), 0.04680001)
        ws.cell(row, _header_col(ws, "R-Multiple"), 1.23456)
        ws.cell(row, _header_col(ws, "Balance After"), 100.123456789)
        ws.cell(row, _header_col(ws, "Balance After")).number_format = "#,##0.0000000000"
    control_row = TRADE_LOG_DATA_START_ROW + len(values)
    for header, value in zip(_PRECISION_PRICE_FIELDS, (None, "unavailable", "=1/7", Decimal("1.2300"), "", float("nan"))):
        ws.cell(control_row, _header_col(ws, header), value)
    formula_cell = ws.cell(control_row, _header_col(ws, "Stop Loss Price"))
    original = {(c.row, c.column): c.value for c in ws._cells.values()}
    ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, "Entry Price")).font = Font(bold=True, color="123456")
    for apply in (lambda: mjw._apply_trade_log_adaptive_formats(ws),
                  lambda: [mjw._apply_trade_log_row_number_formats(ws, row, {}) for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)]):
        apply()
        for offset, value in enumerate(values):
            row = TRADE_LOG_DATA_START_ROW + offset
            for header in _PRECISION_PRICE_FIELDS:
                cell = ws.cell(row, _header_col(ws, header))
                assert cell.value == value and cell.data_type == "n"
                _assert_recorded_price_display(cell)
            assert ws.cell(row, _header_col(ws, "Qty")).number_format == adaptive_number_format(value=0.018264973)
            assert ws.cell(row, _header_col(ws, "Profit %")).number_format == "0.00%"
            assert ws.cell(row, _header_col(ws, "R-Multiple")).number_format == "0.00"
            assert ws.cell(row, _header_col(ws, "Balance After")).number_format == "#,##0.0000000000"
        assert formula_cell.value == "=1/7" and "E+00" in formula_cell.number_format
        count = len(wb._number_formats)
        formats = [c.number_format for c in ws._cells.values()]
        apply()
        assert [c.number_format for c in ws._cells.values()] == formats
        assert len(wb._number_formats) == count
    assert all(ws.cell(*key).value is value or ws.cell(*key).value == value for key, value in original.items())
    path = tmp_path / "price-formats.xlsx"
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(path, "Trade Log", formula_cell.coordinate, 1 / 7)
    reopened = load_workbook(path)
    cached = load_workbook(path, data_only=True)
    try:
        trade = reopened["Trade Log"]
        for offset, value in enumerate(values):
            for header in _PRECISION_PRICE_FIELDS:
                cell = trade.cell(TRADE_LOG_DATA_START_ROW + offset, _header_col(trade, header))
                assert cell.value == value and cell.data_type == "n"
                _assert_recorded_price_display(cell)
        assert trade[formula_cell.coordinate].value == "=1/7"
        assert cached["Trade Log"][formula_cell.coordinate].value == pytest.approx(1 / 7)
        assert trade.cell(TRADE_LOG_DATA_START_ROW, _header_col(trade, "Entry Price")).font.bold
        assert trade.cell(control_row, _header_col(trade, "Exit Price")).value == "unavailable"
    finally:
        reopened.close()
        cached.close()


def test_trade_log_price_precision_survives_incremental_and_preservation_updates(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)
    monkeypatch.setattr(mjw, "assign_trade_numbers_and_create_folders", lambda *a, **kw: {})
    snapshot = sample_snapshot()
    snapshot["stats"] = {"totals": {}, "groups": {"by_market": {"overall": {}, "fx": {}, "crypto": {}}, "risk_expectancy": {}, "duration": {}, "leaders": {}}, "by_instrument": []}
    rows = snapshot["items"]
    for row, entry, stop, target in ((rows[0], 1.17, 1.1626, 1.18), (rows[1], 0.17, 0.16621, 0.18)):
        row.update(entry_price=entry, exit_price=entry, stop_loss=stop, take_profit=target,
                   side="BUY", stop_loss_pct=abs(entry-stop)/entry*100,
                   take_profit_pct=abs(target-entry)/entry*100, commission=2.5,
                   move_to_break_even_trigger_price=0.018264973,
                   move_to_profit_trigger_price=81541.6)
    rows[1]["symbol"] = "LUMIAUSDT"
    path = tmp_path / "price-preservation.xlsx"
    build_master_journal_workbook(snapshot, path, publish_recommendation_assets=False)

    def trade_rows(candidate):
        wb = load_workbook(candidate)
        try:
            ws = wb["Trade Log"]
            return {row["id"]: tuple(ws.cell(_trade_log_row_by_id(ws, row["id"]), col).value for col in range(1, len(TRADE_LOG_HEADERS)+1)) for row in rows}
        finally:
            wb.close()

    before = trade_rows(path)
    changed = dict(rows[0], exit_price=1.175123456)
    original_replace = mjw.os.replace
    inspected = []

    def inspect_install(source, destination):
        if Path(destination) == path:
            actual = trade_rows(Path(source))
            assert actual["t2"] == before["t2"]
            expected = list(before["t1"])
            expected[TRADE_LOG_HEADERS.index("Exit Price")] = changed["exit_price"]
            assert actual["t1"] == tuple(expected)
            inspected.append(True)
        return original_replace(source, destination)

    with monkeypatch.context() as context:
        context.setattr(mjw.os, "replace", inspect_install)
        result = update_master_journal_workbook_incremental(path, [changed], expected_survivor_row_ids=["t1", "t2"])
    assert result["ok"] and result["updated_row_ids"] == ["t1"] and inspected == [True]
    rows[0] = changed
    assert trade_rows(path)["t2"] == before["t2"]
    # Normalize derived sheets after the intended incremental mutation, before
    # establishing the baseline for two strictly unchanged refreshes.
    preparation = update_master_journal_workbook_data_only(path, snapshot, preserve_existing_layout=True, publish_recommendation_assets=False)
    assert preparation["ok"], preparation
    candidate = Path(preparation["candidate_path"])
    assert trade_rows(candidate) == trade_rows(path)
    candidate.replace(path)
    _add_test_chart_with_blank_axis_text(path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1):
        for header in _PRECISION_PRICE_FIELDS:
            ws.cell(row, _header_col(ws, header)).number_format = "0.00"
    ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, "Symbol")).hyperlink = "https://example.invalid/precision"
    ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, "Entry Price")).border = Border(left=Side(style="double", color="123456"))
    wb.save(path)
    wb.close()
    formula = "=0.018264973"
    coordinate = _install_trade_log_formula_cache(path, "t2", "Exit Price", formula, 0.018264973)

    def capture(candidate):
        wb = load_workbook(candidate)
        cells = {}
        formats = {}
        try:
            ws = wb["Trade Log"]
            allowed = {(ws.title, ws.cell(row, _header_col(ws, header)).coordinate) for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1) for header in _PRECISION_PRICE_FIELDS}
            for sheet in wb.worksheets:
                for cell in sheet._cells.values():
                    key = (sheet.title, cell.coordinate)
                    fmt = cell.number_format
                    if key in allowed:
                        formats[key] = fmt
                        cell.number_format = "General"
                    # Normalize only the authorized number-format component;
                    # every other style component and every value stays compared.
                    cells[key] = (type(cell.value).__name__, cell.value, cell.data_type,
                                  tuple(cell._style) if cell.has_style else None,
                                  cell.number_format)
            contract = mjw._workbook_preservation_contract(wb)
            registry = (len(wb._cell_styles), len(wb._number_formats))
        finally:
            wb.close()
        payloads = {}
        with zipfile.ZipFile(candidate) as package:
            for name in package.namelist():
                if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                    root = ET.fromstring(package.read(name))
                    for cell in root.findall(f".//{{{_SPREADSHEETML_NAMESPACE}}}c"):
                        value = cell.find(f"{{{_SPREADSHEETML_NAMESPACE}}}v")
                        formula_node = cell.find(f"{{{_SPREADSHEETML_NAMESPACE}}}f")
                        if value is not None or formula_node is not None:
                            payloads[(name, cell.get("r"))] = (cell.get("t"), value.text if value is not None else None, ET.tostring(formula_node) if formula_node is not None else None)
        return (cells, contract, payloads, mjw._workbook_calculation_signature(candidate), _chart_ooxml_parts(candidate), _chart_relationship_signature(candidate)), formats, registry

    baseline, coarse, _ = capture(path)
    assert baseline[4]
    previous = None
    for iteration in range(2):
        result = update_master_journal_workbook_data_only(path, snapshot, preserve_existing_layout=True, publish_recommendation_assets=False)
        assert result["ok"], result
        assert result["diagnostics"]["trade_log_formula_caches_transplanted"] == 1
        candidate = Path(result["candidate_path"])
        captured, formats, registry = capture(candidate)
        assert captured == baseline
        assert formats != coarse
        checked = load_workbook(candidate)
        cached = load_workbook(candidate, data_only=True)
        try:
            ws = checked["Trade Log"]
            assert ws[coordinate].value == formula
            assert cached["Trade Log"][coordinate].value == 0.018264973
            for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row+1):
                for header in _PRECISION_PRICE_FIELDS:
                    cell = ws.cell(row, _header_col(ws, header))
                    if cell.data_type != "f" and isinstance(cell.value, (int, float)):
                        _assert_recorded_price_display(cell)
            parsed = read_master_journal_source(candidate)
            assert next(row for row in parsed["items"] if row["id"] == "t2")["stop_loss"] == 0.16621
        finally:
            checked.close()
            cached.close()
        if previous is not None:
            assert (formats, registry) == previous
        previous = formats, registry
        candidate.replace(path)


_OFFICE_RELATIONSHIP_NAMESPACE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
)
_PACKAGE_RELATIONSHIP_NAMESPACE = (
    "http://schemas.openxmlformats.org/package/2006/relationships"
)
_SPREADSHEETML_NAMESPACE = (
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
)
_DRAWINGML_CHART_NAMESPACE = (
    "http://schemas.openxmlformats.org/drawingml/2006/chart"
)


def test_existing_workbook_trade_numbers_streams_data_once(monkeypatch, tmp_path):
    path = tmp_path / "existing.xlsx"
    path.write_bytes(b"synthetic")
    rows = [
        ("unused", " F001 ", "unused", "unused", "id-a"),
        ("unused", "0007", "unused", "unused", "dup"),
        ("unused", "C002", "unused", "unused", "id-b"),
        ("unused", "", "unused", "unused", "blank-number"),
        ("unused", "F010", "unused", "unused", "dup"),
    ]
    iterations = []

    class _Worksheet:
        max_row = 9

        def iter_rows(self, **kwargs):
            iterations.append(kwargs)
            return iter(rows)

        def cell(self, *_args, **_kwargs):
            raise AssertionError("data-row cell access must not be used")

    class _Workbook:
        sheetnames = ["Trade Log"]

        def __init__(self):
            self.closed = False
            self.sheet = _Worksheet()

        def __getitem__(self, name):
            assert name == "Trade Log"
            return self.sheet

        def close(self):
            self.closed = True

    workbook = _Workbook()
    monkeypatch.setattr(mjw, "load_workbook", lambda *_args, **_kwargs: workbook)
    monkeypatch.setattr(mjw, "_trade_log_header_map", lambda _ws: {TRADE_NUMBER_HEADER: 2, "Row ID": 5})
    monkeypatch.setattr(mjw, "_trade_log_data_start_row", lambda _ws: 5)

    numbers, by_row_id = mjw._existing_workbook_trade_numbers(path)

    assert numbers == {"F001", "0007", "C002", "F010"}
    assert by_row_id == {"id-a": "F001", "dup": "F010", "id-b": "C002"}
    assert iterations == [{"min_row": 5, "max_row": 9, "min_col": 1, "max_col": 5, "values_only": True}]
    assert workbook.closed is True


def test_existing_workbook_trade_numbers_without_row_id_column(tmp_path):
    path = tmp_path / "without-row-id.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Trade Log"
    headers = [TRADE_NUMBER_HEADER, "Symbol", "Qty"]
    for column, value in enumerate(headers, start=1):
        sheet.cell(1, column, value)
    sheet.cell(2, 1, " F003 ")
    sheet.cell(3, 1, "C004")
    sheet.cell(4, 1, "")
    workbook.save(path)
    workbook.close()

    numbers, by_row_id = mjw._existing_workbook_trade_numbers(path)

    assert numbers == {"F003", "C004"}
    assert by_row_id == {}


def _opc_source_part_for_relationships(relationships_part: str) -> str | None:
    if relationships_part == "_rels/.rels":
        return ""
    path = PurePosixPath(relationships_part)
    if path.parent.name != "_rels" or not path.name.endswith(".rels"):
        return None
    return str(path.parent.parent / path.name.removesuffix(".rels"))


def _opc_resolve_internal_target(source_part: str, target: str) -> str:
    target_path = unquote(urlsplit(str(target or "")).path).replace("\\", "/")
    if target_path.startswith("/"):
        return posixpath.normpath(target_path.lstrip("/"))
    return posixpath.normpath(
        posixpath.join(posixpath.dirname(source_part), target_path)
    )


def _assert_opc_relationship_integrity(path: Path) -> None:
    """Validate r:id references and internal relationship targets generically."""

    with zipfile.ZipFile(path) as package:
        members = set(package.namelist())
        relationships_by_source: dict[str, dict[str, dict[str, str]]] = {}
        failures: list[str] = []

        for relationships_part in sorted(
            name for name in members if name.endswith(".rels")
        ):
            source_part = _opc_source_part_for_relationships(
                relationships_part
            )
            if source_part is None:
                continue
            if source_part and source_part not in members:
                failures.append(
                    f"{relationships_part}: source part is missing: {source_part}"
                )
            root = ET.fromstring(package.read(relationships_part))
            relationships: dict[str, dict[str, str]] = {}
            for relationship in root.findall(
                f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
            ):
                relationship_id = str(relationship.attrib.get("Id") or "")
                relationships[relationship_id] = dict(relationship.attrib)
                if (
                    str(relationship.attrib.get("TargetMode") or "").casefold()
                    == "external"
                ):
                    continue
                resolved_target = _opc_resolve_internal_target(
                    source_part,
                    str(relationship.attrib.get("Target") or ""),
                )
                if resolved_target not in members:
                    failures.append(
                        f"{relationships_part}:{relationship_id} points to "
                        f"missing internal part {resolved_target!r}"
                    )
            relationships_by_source[source_part] = relationships

        relationship_id_attribute = (
            f"{{{_OFFICE_RELATIONSHIP_NAMESPACE}}}id"
        )
        for source_part in sorted(
            name
            for name in members
            if name.endswith((".xml", ".vml"))
            and name != "[Content_Types].xml"
            and not name.endswith(".rels")
        ):
            root = ET.fromstring(package.read(source_part))
            defined_relationship_ids = relationships_by_source.get(
                source_part, {}
            )
            for element in root.iter():
                relationship_id = element.attrib.get(
                    relationship_id_attribute
                )
                if (
                    relationship_id is not None
                    and relationship_id not in defined_relationship_ids
                ):
                    failures.append(
                        f"{source_part}:"
                        f"{element.tag.rsplit('}', 1)[-1]} uses undefined "
                        f"r:id={relationship_id!r}"
                    )

    assert not failures, "\n".join(failures)


def _cf_ranges(ws):
    return [str(k.sqref) for k in ws.conditional_formatting._cf_rules.keys()]

def _cell_covered(ranges, cell):
    row, col = coordinate_to_tuple(cell)
    from openpyxl.utils.cell import range_boundaries
    for rg in ranges:
        for part in rg.split():
            min_col, min_row, max_col, max_row = range_boundaries(part)
            if min_row <= row <= max_row and min_col <= col <= max_col:
                return True
    return False



def _header_col(ws, name: str) -> int:
    if ws.title in {"Trade Log", "All Trades"}:
        return _trade_log_header_map(ws)[name]
    if ws.title in {SYMBOLS_SHEET, "Instrument Averages"}:
        return _instrument_averages_header_map(ws)[name]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    return headers.index(name) + 1


def _calendar_month_cell(ws, year: int, month: str):
    year_col = next(
        col
        for col in range(2, ws.max_column + 1)
        if int(ws.cell(1, col).value or 0) == year
    )
    month_row = next(
        row
        for row in range(2, ws.max_row + 1)
        if str(ws.cell(row, 1).value or "").strip().casefold()
        == month.strip().casefold()
    )
    return ws.cell(month_row, year_col)


def _assert_target_recommendation_is_numeric_or_insufficient(value: object) -> None:
    text = str(value or "").strip()
    if not text:
        return
    assert text not in {
        "Need wins & losses",
        "No eligible winning trades",
        "No eligible losing trades",
        "Need more target data",
        "Insufficient eligible wins",
    }
    assert "Recommended:" in text
    assert text not in {"Reduce target", "Increase target", "Keep target"}
    number_text = text.split("Recommended:", 1)[1].split("R", 1)[0].strip()
    assert number_text
    if "." in number_text:
        assert len(number_text.split(".", 1)[1]) <= 2
    number = float(number_text)
    assert number > 0


def _move_group_ranges(ws):
    header_map = _trade_log_header_map(ws)
    be_cols = [header_map[h] for h in list(MOVE_TO_FIELD_MAP.keys())[:5]]
    profit_cols = [header_map[h] for h in list(MOVE_TO_FIELD_MAP.keys())[5:]]
    return (
        f"{get_column_letter(min(be_cols))}1:{get_column_letter(max(be_cols))}1",
        f"{get_column_letter(min(profit_cols))}1:{get_column_letter(max(profit_cols))}1",
    )


def _trade_data_row(index: int = 0) -> int:
    return TRADE_LOG_DATA_START_ROW + index

def _dashboard_account_balances(ws):
    for row in range(1, ws.max_row + 1):
        for col in range(1, ws.max_column + 1):
            if str(ws.cell(row, col).value or "").strip().lower() != "account balances":
                continue
            header_row = row + 1
            headers = {str(ws.cell(header_row, c).value or "").strip().lower(): c for c in range(col, ws.max_column + 1)}
            account_col = headers["account"]
            balance_col = headers["balance"]
            currency_col = headers["currency"]
            return {
                str(ws.cell(r, account_col).value or "").strip(): (ws.cell(r, balance_col).value, ws.cell(r, currency_col).value)
                for r in range(header_row + 1, ws.max_row + 1)
                if str(ws.cell(r, account_col).value or "").strip()
            }
    return {}


def _stats1_recommendation_row_after_metric(ws, metric_label: str) -> int | None:
    winners_row = next(
        (
            row
            for row in range(1, ws.max_row + 1)
            if str(ws.cell(row, 1).value or "").strip() == "Winners"
        ),
        ws.max_row + 1,
    )
    for row in range(1, winners_row):
        if str(ws.cell(row, 1).value or "").strip() != "Recommendation":
            continue
        nearby_labels = {
            str(ws.cell(prior, 1).value or "").strip()
            for prior in range(max(1, row - 4), row)
        }
        if metric_label in nearby_labels:
            return row
    return None


def _ensure_trade_log_headers(wb) -> None:
    ws = wb["Trade Log"] if "Trade Log" in wb.sheetnames else wb.create_sheet("Trade Log")
    existing = [str(ws.cell(1, col).value or "").strip() for col in range(1, ws.max_column + 1)]
    while existing and not existing[-1]:
        existing.pop()
    if existing and existing == TRADE_LOG_HEADERS_V1[:len(existing)]:
        ws.insert_cols(1)
        existing = []
    if not existing or existing == TRADE_LOG_HEADERS[:len(existing)]:
        for col, header in enumerate(TRADE_LOG_HEADERS, start=1):
            ws.cell(1, col, header)
    _ensure_trade_log_schema(ws)
    instrument_name = SYMBOLS_SHEET if SYMBOLS_SHEET in wb.sheetnames else "Instrument Averages"
    if instrument_name in wb.sheetnames:
        inst = wb[instrument_name]
        _ensure_instrument_averages_schema(inst)


def _sheetnames_without_target_r_metadata(wb) -> list[str]:
    return [name for name in wb.sheetnames if name != TARGET_R_METADATA_SHEET]


def _all_rule_colors(ws):
    out = []
    for rules in ws.conditional_formatting._cf_rules.values():
        for rule in rules:
            dxf = getattr(rule, "dxf", None)
            fill = getattr(getattr(dxf, "fill", None), "fgColor", None)
            font = getattr(getattr(dxf, "font", None), "color", None)
            out.append(((fill.rgb or "") if fill else "", (font.rgb or "") if font else ""))
    return out


def _custom_number_formats(path: Path):
    with zipfile.ZipFile(path) as zf:
        root = ET.fromstring(zf.read("xl/styles.xml"))
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    return [
        str(node.attrib.get("formatCode") or "")
        for node in root.findall(".//x:numFmt", ns)
    ]


def _style_table_signature(path: Path) -> tuple[dict[str, int], str]:
    with zipfile.ZipFile(path) as package:
        root = ET.fromstring(package.read("xl/styles.xml"))
    ns = {"x": _SPREADSHEETML_NAMESPACE}
    counts = {}
    for name in ("cellXfs", "fonts", "fills", "borders", "numFmts"):
        element = root.find(f"x:{name}", ns)
        counts[name] = len(element) if element is not None else 0
    semantic_xml = ET.tostring(root, encoding="utf-8")
    return counts, hashlib.sha256(semantic_xml).hexdigest()


def test_custom_number_format_registry_is_stable_across_reload(tmp_path: Path):
    first_path = tmp_path / "first.xlsx"
    second_path = tmp_path / "second.xlsx"
    dollar = '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'
    duration = "00\\:00\\:00\\:00"
    zero_hide = mjw.ZERO_HIDE_FORMAT

    wb = Workbook()
    ws = wb.active
    wb._number_formats = mjw.IndexedList([dollar, duration, zero_hide])
    for row, number_format in enumerate((zero_hide, dollar, duration), start=1):
        ws.cell(row, 1).value = row
        ws.cell(row, 1).number_format = number_format
        _ = ws.cell(row, 1).style_id

    diagnostics = mjw._normalize_custom_number_format_registry(wb)
    assert diagnostics["changed"] is True
    assert list(wb._number_formats) == [zero_hide, dollar, duration]
    wb.save(first_path)
    wb.close()

    reloaded = load_workbook(first_path)
    reloaded.save(second_path)
    reloaded.close()
    assert _style_table_signature(first_path) == _style_table_signature(second_path)


def _worksheet_relationship_targets(path: Path, sheet_name: str) -> list[str]:
    with zipfile.ZipFile(path) as package:
        worksheet_part = mjw._worksheet_ooxml_part_name(
            package,
            sheet_name,
        )
        worksheet_path = PurePosixPath(worksheet_part)
        relationships_part = str(
            worksheet_path.parent
            / "_rels"
            / f"{worksheet_path.name}.rels"
        )
        root = ET.fromstring(package.read(relationships_part))
    return [
        str(node.attrib.get("Target") or "")
        for node in root.findall(
            f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
        )
    ]


def sample_snapshot():
    return {
        'updated_at':'2026-05-10T00:00:00Z',
        'items':[
            {'id':'t1','row_type':'trade','symbol':'EURUSD','asset_class':'fx','side':'BUY','open_time':'2026-05-01T00:00:00Z','close_time':'2026-05-01T01:00:00Z','net_profit':120.5,'result_pct':2.3,'r_multiple':1.2,'stop_loss':1.09,'take_profit':1.12,'entry_price':1.1,'trade_duration_seconds':3700,'analysis_balance_after_trade':1000,'account':'OANDA DEMO','setup':'S1'},
            {'id':'t2','row_type':'trade','symbol':'BTCUSDT','asset_class':'crypto','side':'SELL','open_time':'2026-05-02T00:00:00Z','close_time':'2026-05-02T02:00:00Z','net_profit':-50.0,'result_pct':-1.1,'r_multiple':-0.8,'stop_loss':61000,'take_profit':59000,'entry_price':60000,'trade_duration_seconds':7215,'analysis_balance_after_trade':950,'account':'BYBIT','setup':'S2'},
        ],
        'stats':{'totals':{'trades':2,'wins':1,'losses':1,'break_even':0,'win_rate_pct':50.0,'net_profit_total':70.5,'gross_gain':120.5,'gross_loss':50.0,'money_by_currency':{'net_profit_total':{'AUD':70.5},'gross_gain':{'AUD':120.5},'gross_loss':{'AUD':50.0},'max_gain':{'AUD':120.5},'max_loss':{'AUD':50.0}}},'groups':{'by_market':{'overall':{'trades':2,'wins':1,'losses':1,'break_even':0,'win_rate_pct':50.0,'net_profit_total':70.5,'gross_gain':120.5,'gross_loss':50.0,'avg_result_pct':0.6,'min_result_pct':-1.1,'max_result_pct':2.3,'avg_r_multiple':0.2,'min_r_multiple':-0.8,'max_r_multiple':1.2,'max_gain':120.5,'max_loss':50.0,'avg_stop_pct':1.1,'avg_target_pct':2.2,'avg_duration_seconds':5457,'money_by_currency':{'net_profit_total':{'AUD':70.5},'gross_gain':{'AUD':120.5},'gross_loss':{'AUD':50.0},'max_gain':{'AUD':120.5},'max_loss':{'AUD':50.0}},'metric_sources':{'min_result_pct':{'symbol':'BTCUSDT','date':'2026-05-02'},'max_result_pct':{'symbol':'EURUSD','date':'2026-05-01'}}},'fx':{},'crypto':{}},'risk_expectancy':{'avg_stop_pct_winners':1,'avg_stop_pct_losers':2,'avg_target_pct_winners':3,'avg_target_pct_losers':4,'avg_result_pct_winners':2.3,'avg_result_pct_losers':-1.1,'avg_r_multiple_winners':1.2,'avg_r_multiple_losers':-0.8,'max_drawdown_pct':5,'avg_drawdown_pct':2},'duration':{'overall_avg_seconds':5457,'overall_shortest_seconds':3700,'overall_longest_seconds':7215,'fx_shortest_seconds':3700,'fx_longest_seconds':3700,'crypto_shortest_seconds':7215,'crypto_longest_seconds':7215},'leaders':{}},'by_instrument':[{'symbol':'EURUSD','asset_class':'fx','total_trades':1,'long_trades':1,'short_trades':0,'wins':1,'losses':0,'break_even':0,'net_profit_total':120.5,'avg_net_profit':120.5,'win_rate_pct':100,'avg_sl_pct_wins':1,'avg_sl_pct_losses':None,'avg_tp_pct_wins':2,'avg_tp_pct_losses':None,'avg_trade_duration_seconds':3700,'min_trade_duration_seconds':3700,'max_trade_duration_seconds':3700}]},
        'balances':[{'account_label':'BYBIT','balance':10.123456789,'currency':'USDT','as_of':'2026-05-10'}]
    }


def test_trade_number_link_font_changes_preserve_targets_and_other_styles(tmp_path: Path, monkeypatch):
    from openpyxl.worksheet.hyperlink import Hyperlink
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for values in mjw._trade_log_three_row_header_values():
        ws.append(values)
    for row, value in enumerate(("F1", "F2", "F3", '=HYPERLINK("https://example.invalid/formula","F4")', "unlinked"), 4):
        ws.cell(row, 1, value)
        ws.cell(row, 1).font = Font(name="Arial", size=10 + row, bold=row % 2 == 0,
                                    italic=True, strike=True, color="FF123456")
        ws.cell(row, 1).fill = PatternFill("solid", fgColor=PROFIT_FILL if row % 2 else LOSS_FILL)
        ws.cell(row, 1).border = Border(bottom=Side(style="double", color="123456"))
        ws.cell(row, 1).alignment = Alignment(horizontal="right", wrap_text=True)
        ws.cell(row, 1).number_format = "0"
    ws["A4"].font = Font(name="Calibri", size=11, color=mjw.Color(theme=10), underline="single")
    ws["A4"].hyperlink = "https://example.invalid/reference"
    ws["A6"].hyperlink = Hyperlink(ref="A6", target="../retained", location="original", display="trade", tooltip="keep", id="rId9")
    retained = copy(ws["A6"].hyperlink)
    folder = tmp_path / "F2"
    folder.mkdir()
    monkeypatch.setattr(mjw, "resolve_trade_folder_link", lambda number, **kw: (folder.as_uri(), "") if number == "F2" else (None, "unavailable"))
    before = {cell.coordinate: (copy(cell._style), copy(cell.font), cell.value) for cell in (ws[f"A{r}"] for r in range(4, 9))}
    diagnostics = {}
    mjw._apply_trade_number_hyperlinks(ws, diagnostics)
    assert ws["A5"].hyperlink.target == folder.as_uri()
    assert ws["A6"].hyperlink == retained
    assert diagnostics["trade_number_hyperlink_unresolved"][-1]["trade_number"] == "unlinked"
    for row in range(4, 8):
        cell = ws.cell(row, 1)
        old_style, old_font, value = before[cell.coordinate]
        actual = copy(cell.font)
        assert actual.color == ws["A4"].font.color and actual.u == "single"
        actual.color, actual.u = old_font.color, old_font.u
        assert actual == old_font and cell.value == value
        style = copy(cell._style)
        style.fontId = old_style.fontId
        if row == 5:  # Existing link creation sets text format; font-only helper does not.
            style.numFmtId = old_style.numFmtId
        assert style == old_style
    assert ws["A8"]._style == before["A8"][0] and ws["A8"].hyperlink is None
    path = tmp_path / "links.xlsx"
    wb.save(path)
    wb.close()
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    registry = (len(wb._fonts), len(wb._cell_styles))
    for _ in range(3):
        assert mjw._apply_trade_number_link_fonts(ws) == 0
        for row in range(4, 9):
            ws.cell(row, 1).style_id
    assert (len(wb._fonts), len(wb._cell_styles)) == registry
    assert ws["A6"].hyperlink.target == retained.target
    assert ws["A7"].value == before["A7"][2]
    # An unstyled newly generated first row must select the verified default.
    ws["A4"].font = Font(name="Verdana", size=17, italic=True)
    mjw._apply_trade_number_link_fonts(ws)
    assert ws["A4"].font.color == mjw.Color(theme=10) and ws["A4"].font.u == "single"
    assert ws["A4"].font.name == "Verdana" and ws["A4"].font.italic
    wb.close()


def test_trade_number_link_fonts_survive_trade_updates_and_appends(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)
    monkeypatch.setattr(mjw, "assign_trade_numbers_and_create_folders", lambda *a, **kw: {})
    folder = tmp_path / "trade-fixture"
    folder.mkdir()
    monkeypatch.setattr(mjw, "resolve_trade_folder_link", lambda *a, **kw: (folder.as_uri(), ""))
    snapshot = sample_snapshot()
    for i, row in enumerate(snapshot["items"], 1):
        row["trade_number"] = f"F{i}"
    path = tmp_path / "updates.xlsx"
    build_master_journal_workbook(snapshot, path, publish_recommendation_assets=False)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    assert ws["A4"].font.color == mjw.Color(theme=10) and ws["A4"].font.u == "single"
    row_number = _trade_log_row_by_id(ws, "t2")
    cell = ws.cell(row_number, 1)
    cell.font = Font(name="Verdana", size=15, bold=True, italic=True, color="112233")
    cell.border = Border(bottom=Side(style="double"))
    authored_border = copy(cell.border)
    retained_target = cell.hyperlink.target
    wb.save(path)
    wb.close()
    changed = dict(snapshot["items"][0], net_profit=119.5)
    appended = dict(snapshot["items"][1], id="t3", trade_number="F3", open_time="2026-05-03T00:00:00Z", close_time="2026-05-03T01:00:00Z")
    result = update_master_journal_workbook_incremental(path, [changed, appended], expected_survivor_row_ids=["t1", "t2", "t3"])
    assert result["ok"] and result["inserted_row_ids"] == ["t3"] and result["updated_row_ids"] == ["t1"]
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    for row in range(4, 7):
        assert ws.cell(row, 1).font.color == mjw.Color(theme=10) and ws.cell(row, 1).font.u == "single"
    assert ws.cell(row_number, 1).font.name == "Verdana" and ws.cell(row_number, 1).font.bold
    assert ws.cell(row_number, 1).border == authored_border and ws.cell(row_number, 1).hyperlink.target == retained_target
    assert _cell_fill_rgb(ws.cell(6, 1)) == LOSS_FILL
    # Reintroduce the stale authored font to exercise restoration after regeneration.
    ws.cell(row_number, 1).font = Font(name="Verdana", size=15, bold=True, italic=True, color="112233")
    wb.save(path)
    wb.close()
    snapshot["items"] = [changed, snapshot["items"][1], appended]
    result = update_master_journal_workbook_data_only(path, snapshot, preserve_existing_layout=True, publish_recommendation_assets=False)
    assert result["ok"], result
    # The caller installs this updater's verified candidate (temporary fixture only).
    mjw.os.replace(result["candidate_path"], path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    cell = ws.cell(_trade_log_row_by_id(ws, "t2"), 1)
    assert cell.font.color == mjw.Color(theme=10) and cell.font.u == "single"
    assert cell.font.name == "Verdana" and cell.font.size == 15 and cell.font.bold and cell.font.italic
    assert cell.border == authored_border and cell.hyperlink.target == retained_target
    cell.font = Font(name="Verdana", color="112233")
    wb.save(path)
    before_balance = mjw._incremental_trade_log_preservation_signature(ws)
    wb.close()
    monkeypatch.setattr(mjw, "_apply_trade_number_link_fonts", lambda *a: pytest.fail("balance-only font scan"))
    result = update_master_journal_workbook_incremental(path, [], account_balance={"account_label": "BYBIT", "balance": 4321.25, "currency": "USDT", "as_of": "2026-05-10T12:00:00Z", "balance_source": "trade_timeline"})
    assert result["ok"]
    wb = load_workbook(path)
    assert mjw._incremental_trade_log_preservation_signature(wb["Trade Log"]) == before_balance
    wb.close()


def test_trade_number_font_package_repair_is_preserving_and_atomic(tmp_path: Path, monkeypatch):
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for values in mjw._trade_log_three_row_header_values():
        ws.append(values)
    ws["A4"] = "F1"
    ws["A4"].hyperlink = "../original"
    ws["A4"].font = Font(color=mjw.Color(theme=10), underline="single")
    ws["A5"] = "F2"
    ws["A5"].hyperlink = "https://example.invalid/keep"
    ws["A5"].hyperlink.tooltip = "unchanged tooltip"
    ws["A5"].font = Font(name="Arial", size=16, bold=True, italic=True, color="123456")
    ws["A5"].fill = PatternFill("solid", fgColor=LOSS_FILL)
    ws["A6"] = '=HYPERLINK("../formula","F3")'
    ws["A7"] = "unlinked"
    ws["B5"]._style = copy(ws["A5"]._style)  # Shared style must stay intact.
    ws["B6"] = "=1+1"
    ws.freeze_panes = "A4"
    volume = 1400
    volume_changed = 0
    for index in range(volume):
        row = index + 8
        cell = ws.cell(row, 1, f"F{row}")
        cell._style = copy(ws["A4" if index % 5 == 0 else "A5"]._style)
        if index % 5:
            font = copy(cell.font)
            font.name = ("Arial", "Verdana", "Calibri")[index % 3]
            font.italic = bool(index % 2)
            font.size = 10 + index % 4
            cell.font = font
            volume_changed += 1
        cell.border = Border(bottom=Side(style="double"))
        cell.alignment = Alignment(horizontal="right", wrap_text=True)
        cell.fill = PatternFill("solid", fgColor=PROFIT_FILL if index % 2 else LOSS_FILL)
        cell.number_format = "0"
        cell.hyperlink = f"../volume/{row}"
        cell.hyperlink.location = "original-location"
        cell.hyperlink.display = f"display-{row}"
        cell.hyperlink.tooltip = f"tooltip-{row}"
        ws.cell(row, 2)._style = copy(cell._style)
    before_volume = {
        row: (copy(ws.cell(row, 1).font), copy(ws.cell(row, 1)._style),
              copy(ws.cell(row, 1).hyperlink), ws.cell(row, 1).value)
        for row in range(8, volume + 8)
    }
    # Count full XML traversals and visited tags, independently of elapsed time.
    traversal_counts = []
    cell_tag_pattern = mjw._TRADE_NUMBER_CELL_TAG_RE
    class CountingCellTags:
        def sub(self, callback, payload):
            visited = 0
            def visit(match):
                nonlocal visited
                visited += 1
                return callback(match)
            result = cell_tag_pattern.sub(visit, payload)
            traversal_counts.append(visited)
            return result
    monkeypatch.setattr(mjw, "_TRADE_NUMBER_CELL_TAG_RE", CountingCellTags())
    source_dir = tmp_path / "active"
    source_dir.mkdir()
    path = source_dir / "journal.xlsx"
    wb.save(path)
    wb.close()
    # Authored formula caches are copied as raw bytes by the package repair.
    with zipfile.ZipFile(path) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(b"<v></v>", b"<v>2</v>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, payload in parts.items():
            z.writestr(name, payload)
    original = path.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    monkeypatch.setattr(mjw, "resolve_trade_folder_link", lambda *a, **kw: pytest.fail("repair resolved a folder"))
    validator = mjw._validate_trade_number_font_package
    with monkeypatch.context() as patch:
        patch.setattr(mjw, "_validate_trade_number_font_package", lambda *a: (_ for _ in ()).throw(RuntimeError("validation rejected")))
        patch.setattr(mjw.os, "replace", lambda *a: pytest.fail("invalid candidate replaced original"))
        with pytest.raises(RuntimeError, match="validation rejected"):
            mjw.repair_trade_number_link_fonts_package(path, tmp_path / "rejected.xlsx", expected_sha256=digest)
    assert path.read_bytes() == original
    # A concurrent edit detected immediately before replacement must also be retained.
    with monkeypatch.context() as patch:
        def concurrent_edit(*args):
            result = validator(*args)
            path.write_bytes(original + b"concurrent edit")
            return result
        patch.setattr(mjw, "_validate_trade_number_font_package", concurrent_edit)
        with pytest.raises(RuntimeError, match="changed or was opened"):
            mjw.repair_trade_number_link_fonts_package(path, tmp_path / "concurrent.xlsx", expected_sha256=digest)
    assert path.read_bytes() == original + b"concurrent edit"
    path.write_bytes(original)
    replace = mjw.os.replace
    installs = []
    def checked_replace(candidate, destination):
        assert Path(destination) == path and path.read_bytes() == original
        installs.append(candidate)
        replace(candidate, destination)
    monkeypatch.setattr(mjw.os, "replace", checked_replace)
    traversal_counts.clear()
    manifest = mjw.repair_trade_number_link_fonts_package(path, tmp_path / "candidate.xlsx", expected_sha256=digest)
    assert len(installs) == 1 and manifest["repaired_cells"] == 2 + volume_changed and manifest["linked_cells"] == 3 + volume
    assert len(traversal_counts) == 3  # Generation once; validation source/candidate once each.
    assert len(set(traversal_counts)) == 1 and traversal_counts[0] >= volume
    assert set(manifest["changed_parts"]) == {"xl/styles.xml", "xl/worksheets/sheet1.xml"}
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    assert ws["A5"].font.name == "Arial" and ws["A5"].font.size == 16
    assert ws["A5"].font.color == ws["A4"].font.color and ws["A5"].font.u == "single"
    assert ws["B5"].font.color.rgb == "00123456" and ws["B5"].font.u is None
    assert ws["A7"].font.u is None
    for row, (old_font, old_style, old_link, value) in before_volume.items():
        cell = ws.cell(row, 1)
        assert cell.value == value
        assert cell.hyperlink.target == old_link.target
        assert cell.hyperlink.location == old_link.location
        assert cell.hyperlink.display == old_link.display and cell.hyperlink.tooltip == old_link.tooltip
        assert cell.font.color == ws["A4"].font.color and cell.font.u == "single"
        font = copy(cell.font)
        font.color, font.u = old_font.color, old_font.u
        assert font == old_font
        style = copy(cell._style)
        style.fontId = old_style.fontId
        assert style == old_style and ws.cell(row, 2)._style == old_style
    registry = (len(wb._fonts), len(wb._cell_styles))
    wb.close()
    # A second isolated application is a package no-op with no new styles.
    repaired = path.read_bytes()
    monkeypatch.setattr(mjw.os, "replace", replace)
    traversal_counts.clear()
    manifest = mjw.repair_trade_number_link_fonts_package(path, tmp_path / "repeat.xlsx", expected_sha256=hashlib.sha256(repaired).hexdigest())
    assert manifest["repaired_cells"] == 0 and manifest["changed_parts"] == []
    assert len(traversal_counts) == 3 and len(set(traversal_counts)) == 1
    with zipfile.ZipFile(path) as package:
        ns = {"s": mjw._SPREADSHEETML_NAMESPACE}
        root = ET.fromstring(package.read("xl/styles.xml"))
        assert (len(root.find("s:fonts", ns)), len(root.find("s:cellXfs", ns))) == registry


def test_single_builder_definition():
    src = Path('tools/master_journal_workbook.py').read_text(encoding='utf-8')
    assert src.count('def build_master_journal_workbook') == 1


def test_recommendation_sanitizer_hides_internal_reason_keys():
    raw = (
        "Decrease stop \u2014 Recommended: 0.99% "
        "(0.01 pp below loss average; exact_tie_goal_preference_decrease; "
        "unexpected_debug_reason_code)"
    )
    cleaned = _sanitize_recommendation_text(STOP_RECOMMENDATION_HEADER, raw)
    assert "exact tie, so a small decrease is preferred" in cleaned
    assert "unexpected debug reason code" in cleaned
    assert "exact_tie_goal_preference_decrease" not in cleaned
    assert "unexpected_debug_reason_code" not in cleaned


@pytest.mark.parametrize(
    "message",
    [
        "not_enough_eligible_wins",
        "Not enough eligible wins",
        "Insufficient target sample",
        "Need both wins and losses",
        "Target recommendation unavailable",
        "Missing stop data",
        "Too few eligible losses",
        "No winning samples",
        "No losing samples",
        "zero winners",
        "0 eligible wins",
        "Reduce target",
        "Increase stop loss",
    ],
)
def test_recommendation_sanitizer_blanks_equivalent_insufficient_messages(
    message: str,
) -> None:
    assert _sanitize_recommendation_text(
        TARGET_RECOMMENDATION_HEADER, message
    ) == ""
    assert _sanitize_recommendation_text(
        STOP_RECOMMENDATION_HEADER, message
    ) == ""


def test_stats_and_symbols_fall_back_to_trade_rows_when_stats_are_empty(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["stats"] = {
        "totals": {},
        "groups": {
            "by_market": {"overall": {}, "fx": {}, "crypto": {}},
            "risk_expectancy": {},
            "duration": {},
            "leaders": {},
        },
        "by_instrument": [],
    }
    out = tmp_path / "trade-row-derived-stats.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    stats1 = wb[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or "").strip(): row for row in range(1, stats1.max_row + 1)}

    assert stats1.cell(labels["Trades"], 2).value == 2
    assert stats1.cell(labels["Trades"], 3).value == 1
    assert stats1.cell(labels["Trades"], 4).value == 1
    assert stats1.cell(labels["R expectancy"], 2).value == pytest.approx(0.2)
    assert stats1.cell(labels["R expectancy"], 3).value == pytest.approx(1.2)
    assert stats1.cell(labels["R expectancy"], 4).value == pytest.approx(-0.8)

    symbols = wb[SYMBOLS_SHEET]
    headers = _instrument_averages_header_map(symbols)
    assert headers["Longs"] != headers["Shorts"]
    symbol_rows = {
        str(symbols.cell(row, headers["Symbol"]).value or "").strip().upper(): row
        for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
        if str(symbols.cell(row, headers["Symbol"]).value or "").strip()
    }
    assert {"EURUSD", "BTCUSDT"}.issubset(symbol_rows)
    assert symbols.cell(symbol_rows["EURUSD"], headers["Trades"]).value == 1
    assert symbols.cell(symbol_rows["EURUSD"], headers["Longs"]).value == 1
    assert symbols.cell(symbol_rows["BTCUSDT"], headers["Shorts"]).value == 1
    assert headers["Avg stop %"] == headers["Win Rate %"] + 1
    assert headers["Avg stop % (W)"] == headers["Avg stop %"] + 1
    assert headers[STOP_RECOMMENDATION_HEADER] == headers["Avg stop % (L)"] + 1
    assert headers["Avg target %"] == headers[STOP_RECOMMENDATION_HEADER] + 1
    assert headers["Avg target % (W)"] == headers["Avg target %"] + 1
    assert headers[TARGET_RECOMMENDATION_HEADER] == headers["Avg target % (L)"] + 1
    eurusd = symbol_rows["EURUSD"]
    btcusdt = symbol_rows["BTCUSDT"]
    assert symbols.cell(eurusd, headers["Avg stop %"]).value == pytest.approx(abs(1.1 - 1.09) / 1.1)
    assert symbols.cell(eurusd, headers["Avg target %"]).value == pytest.approx(abs(1.12 - 1.1) / 1.1)
    assert symbols.cell(btcusdt, headers["Avg stop %"]).value == pytest.approx(abs(61000 - 60000) / 60000)
    assert symbols.cell(btcusdt, headers["Avg target %"]).value == pytest.approx(abs(59000 - 60000) / 60000)
    wb.close()


def test_preservation_update_keeps_full_stats1_presentation_and_authoritative_recommendations(tmp_path: Path, monkeypatch):
    """Regression: STATS1 is an authored dashboard, not a semantic template."""
    snapshot = sample_snapshot()
    fx_loss = dict(snapshot["items"][0])
    fx_loss.update(id="fx-loss", net_profit=-40.0, result_pct=-1.0, r_multiple=-1.0, stop_loss=1.08)
    crypto_win = dict(snapshot["items"][1])
    crypto_win.update(id="crypto-win", net_profit=30.0, result_pct=1.2, r_multiple=2.4, stop_loss=59400)
    snapshot["items"].extend((fx_loss, crypto_win))
    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(snapshot, path, publish_recommendation_assets=False)
    template = tmp_path / "existing-layout-template.xlsx"
    shutil.copyfile(path, template)

    # The data-only update itself is the unit under test.  Its internal fresh
    # workbook build is only used as a non-STATS1 template source and accounts
    # for most of this focused fixture's runtime, so reuse the equivalent
    # already-built layout rather than perform a second unrelated full build.
    monkeypatch.setattr(
        mjw,
        "build_master_journal_workbook",
        lambda _snapshot, output_path, **_kwargs: shutil.copyfile(template, output_path),
    )

    wb = load_workbook(path)
    try:
        stats1 = wb[STATS1_SHEET]
        # Deliberately author non-template presentation on populated and blank
        # dashboard cells, plus a non-default view/dimension state.
        for coordinate in ("B26", "C26", "D26", "B31", "C31", "D31", "D136"):
            cell = stats1[coordinate]
            cell.font = Font(name="Calibri", size=11, bold=True, italic=True, color="123456")
            cell.fill = PatternFill("solid", fgColor="ABCDEF")
            cell.number_format = '0.0000" authored"'
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True, indent=1, text_rotation=13)
        stats1.column_dimensions["B"].width = 65
        stats1.row_dimensions[26].height = 14.5
        stats1.freeze_panes = "B2"
        stats1.sheet_view.zoomScale = 115
        wb.save(path)
    finally:
        wb.close()

    before_wb = load_workbook(path, data_only=False)
    try:
        before = mjw._workbook_preservation_contract(before_wb)
    finally:
        before_wb.close()
    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=True,
    )
    assert result["ok"] is True, result
    Path(result["candidate_path"]).replace(path)
    after_wb = load_workbook(path, data_only=False)
    try:
        after = mjw._workbook_preservation_contract(after_wb)
        assert after["stats1_presentation"] == before["stats1_presentation"]
        assert after["stats1_static_values"] == before["stats1_static_values"]
        stats1 = after_wb[STATS1_SHEET]
        for market, col, scope in (
            ("overall", 2, "overall"), ("fx", 3, "fx"), ("crypto", 4, "crypto"),
        ):
            expected = mjw._distance_recommendation_summary(
                snapshot["items"] if market == "overall" else [
                    row for row in snapshot["items"] if row["asset_class"] == market
                ],
                scope="overall" if market == "overall" else "standard",
            )
            assert stats1.cell(26, col).value == expected[STOP_RECOMMENDATION_HEADER]
            assert stats1.cell(31, col).value == expected[TARGET_RECOMMENDATION_HEADER]
            for metric, row, header, unit, marker_key in (
                ("stop", 26, STOP_RECOMMENDATION_HEADER, "%", "stop_loss_recommended_pct"),
                ("target", 31, TARGET_RECOMMENDATION_HEADER, "R", "target_r_recommended"),
            ):
                workbook_text = str(stats1.cell(row, col).value or "")
                artifact = (
                    path.parent / "Trading Journal.assets" / "recommendations" / f"{scope}-{metric}.html"
                ).read_text(encoding="utf-8")
                visible = unescape(re.search(
                    r'<section class="recommendation"[^>]*><strong>Workbook recommendation</strong><p>(.*?)</p>',
                    artifact,
                ).group(1))
                marker = float(re.search(
                    r'data-recommended-value="([0-9.]+)"', artifact,
                ).group(1))
                value = float(re.search(
                    rf"Recommended:\\s*([0-9.]+){unit}", workbook_text,
                ).group(1))
                assert workbook_text == visible
                assert value == pytest.approx(marker)
                assert workbook_text == expected[header]
                if metric == "target":
                    assert value >= 2.0
    finally:
        after_wb.close()


def test_stats1_streak_details_are_repaired_under_their_own_streak_rows(tmp_path: Path):
    snapshot = sample_snapshot()
    path = tmp_path / "streak-order.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or "").strip(): row for row in range(1, stats1.max_row + 1)}
    best = labels["Best Win Streak"]
    rows = [
        [stats1.cell(row, col).value for col in range(1, 5)]
        for row in range(best, best + 6)
    ]
    for offset, source in enumerate([0, 3, 1, 2, 4, 5]):
        for col, value in enumerate(rows[source], start=1):
            stats1.cell(best + offset, col).value = value
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or "").strip(): row for row in range(1, stats1.max_row + 1)}
    best = labels["Best Win Streak"]
    assert [stats1.cell(best + offset, 1).value for offset in range(6)] == [
        "Best Win Streak",
        "Start",
        "End",
        "Worst Losing Streak",
        "Start",
        "End",
    ]
    wb.close()


def test_stats_tables_get_clean_group_borders(tmp_path: Path):
    out = tmp_path / "clean-borders.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    stats1 = wb[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or "").strip(): row for row in range(1, stats1.max_row + 1)}
    assert stats1["A1"].border.left.style == "medium"
    assert stats1.cell(labels["R expectancy"], 4).border.right.style == "medium"
    assert stats1.cell(labels["Best Win Streak"], 1).border.top.style == "medium"
    assert not any(rng.min_col <= 4 and rng.min_row <= stats1.max_row for rng in stats1.merged_cells.ranges)

    stats2 = wb[STATS2_SHEET]
    assert stats2["A1"].border.left.style == "medium"
    assert stats2["E2"].border.right.style == "medium"
    assert _cell_fill_rgb(stats2["E3"]) == ""
    wb.close()


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (3661, "1H 1M 1S"),
        (180, "3M 0S"),
        (59, "59S"),
        (90061, "1D 1H 1M 1S"),
    ],
)
def test_format_duration_display_suppresses_leading_units(seconds, expected):
    assert _format_duration_display(seconds) == expected
    assert _parse_duration_text(expected) == pytest.approx(seconds)


def test_deterministic_extreme_ties_ignore_input_order():
    from tools.master_journal_workbook import _pick_deterministic_extreme

    later = {
        "id": "trade-b",
        "symbol": "EURUSD",
        "close_time": "2026-05-02T00:00:00Z",
    }
    earlier = {
        "id": "trade-a",
        "symbol": "EURUSD",
        "close_time": "2026-05-01T00:00:00Z",
    }
    samples = [(1.25, later), (1.25, earlier)]
    assert _pick_deterministic_extreme(samples, "min")[1]["id"] == "trade-a"
    assert _pick_deterministic_extreme(list(reversed(samples)), "min")[1]["id"] == "trade-a"
    assert _pick_deterministic_extreme(samples, "max")[1]["id"] == "trade-a"


def test_generated_workbook_duration_styles_are_excel_safe(tmp_path: Path):
    journal_dir = tmp_path / "journal"
    out = journal_dir / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)

    invalid_tokens = ("[>=1000000]", "[>=10000]", "[>=100]")
    custom_formats = _custom_number_formats(out)
    assert DURATION_NUMBER_FORMAT == r"00\:00\:00\:00"
    assert not any(all(token in fmt for token in invalid_tokens) for fmt in custom_formats)

    wb = load_workbook(out)
    try:
        assert wb.active.title == STATS1_SHEET
    finally:
        wb.close()


def test_legacy_duration_format_registry_entries_are_removed_from_styles(tmp_path: Path):
    invalid_format = (
        '[>=1000000]00 "days", 00 "hours", 00 "minutes", 00 "seconds";'
        '[>=10000]00 "hours", 00 "minutes", 00 "seconds";'
        '[>=100]00 "minutes", 00 "seconds";'
        '00 "seconds"'
    )
    path = tmp_path / "stale_duration_style.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["A1"] = 10101
    ws["A1"].number_format = invalid_format
    wb.save(path)
    wb.close()

    wb = load_workbook(path)
    try:
        wb.active["A1"].number_format = "General"
        _repair_legacy_duration_number_formats(wb)
        wb.save(path)
    finally:
        wb.close()

    invalid_tokens = ("[>=1000000]", "[>=10000]", "[>=100]")
    custom_formats = _custom_number_formats(path)
    assert not any(all(token in fmt for token in invalid_tokens) for fmt in custom_formats)


def test_dashboard_parity_and_equity(tmp_path: Path):
    out=tmp_path/'Trading Journal.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    assert wb.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(wb)[len(SHEET_ORDER):] == expected_report_sheet_names(sample_snapshot())
    vals=[
        str(ws.cell(r,c).value or '')
        for ws in (wb[STATS1_SHEET], wb[STATS2_SHEET])
        for r in range(1,220)
        for c in range(1,15)
    ]
    assert 'Account Balances' in vals and 'Main Stats' not in vals and 'Label' not in vals
    for label in ['Overall','Winners','Losers','Drawdown','FX','Crypto','Win rate','R expectancy','Gross IR gain','Max R loss','Max R win','Min duration','Max Move to Profit','Side','Patterns','Timeframe','Commission']:
        assert label in vals
    assert 'Instrument leaders' not in vals
    assert any(isinstance(wb[STATS1_SHEET].cell(r,c).value, float) for r in range(1,220) for c in range(1,13))
    assert wb[STATS1_SHEET]["A8"].value == "Net P/L Percentage"
    assert wb[STATS1_SHEET]["A9"].value == "Net P/L R multiples"
    assert wb[STATS1_SHEET]["A14"].value == "Percentage expectancy"
    assert wb[STATS1_SHEET]["A15"].value == "R expectancy"
    assert wb[STATS1_SHEET]["B8"].value == pytest.approx(0.012)
    assert all(wb[STATS1_SHEET][coord].number_format == '0.00%' for coord in ('C8','D8','C10','D10'))
    assert all(wb[STATS1_SHEET][coord].number_format == '0.000"R"' for coord in ('C9','D9'))
    assert any(
        isinstance(wb[STATS1_SHEET].cell(r, c).value, str) and
        str(wb[STATS1_SHEET].cell(r, c).number_format or "") == "General" and
        _parse_duration_text(wb[STATS1_SHEET].cell(r, c).value) is not None
        for r in range(1,220) for c in range(1,13)
    )
    assert 'Equity Curve' not in wb.sheetnames
    ranges = _cf_ranges(wb[STATS1_SHEET])
    assert all(not r.startswith("B1:K") for r in ranges)
    assert not _cell_covered(ranges, "B3")  # Trades count should not be profit/loss colored


def test_report_refresh_preserves_manual_sheet_order_and_active_selection() -> None:
    wb = Workbook()
    wb.active.title = SHEET_ORDER[0]
    for name in [
        *SHEET_ORDER[1:],
        " SIM",
        *expected_report_sheet_names(sample_snapshot()),
    ]:
        wb.create_sheet(name)
    original_order = [
        *SHEET_ORDER,
        " SIM",
        *expected_report_sheet_names(sample_snapshot()),
    ]
    wb._sheets = [wb[name] for name in original_order]
    wb.active = wb.sheetnames.index(" SIM")
    for ws in wb.worksheets:
        ws.sheet_view.tabSelected = ws.title == " SIM"

    _ensure_report_sheets(wb, sample_snapshot(), {})

    assert wb.sheetnames == original_order
    assert wb.active.title == " SIM"
    assert [
        ws.title for ws in wb.worksheets if ws.sheet_view.tabSelected
    ] == [" SIM"]
    wb.close()


def test_data_only_refresh_preserves_exact_sheet_views(tmp_path: Path) -> None:
    snapshot = sample_snapshot()
    path = tmp_path / "preserve-sheet-views.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    wb.active = wb.sheetnames.index("Trade Log")
    for ws in wb.worksheets:
        ws.sheet_view.tabSelected = ws.title == "Trade Log"
    stats = wb[STATS1_SHEET]
    stats.freeze_panes = "B2"
    stats.sheet_view.selection = [
        Selection(
            pane="bottomRight",
            activeCell="C7",
            sqref="C7",
        )
    ]
    stats["C7"].alignment = Alignment(
        horizontal="right",
        vertical="top",
        wrap_text=True,
    )
    stats["C7"].number_format = '0.0000" preserved"'
    stats.sheet_format.defaultRowHeight = 17.25
    stats.conditional_formatting.add(
        "C7:C9",
        FormulaRule(
            formula=["C7>0"],
            fill=PatternFill(
                fill_type="solid",
                fgColor="FFF2CC",
            ),
        ),
    )
    grouped_validation = DataValidation(
        type="list",
        formula1='"Yes,No"',
    )
    grouped_validation.add("C7")
    grouped_validation.add("C9")
    stats.add_data_validation(grouped_validation)
    stats["B3"].value = -999
    stats["B3"].hyperlink = "../../../Users/example/stale-dashboard-link"
    trade_log = wb["Trade Log"]
    trade_number_cell = trade_log.cell(
        TRADE_LOG_DATA_START_ROW,
        _trade_log_header_map(trade_log)[TRADE_NUMBER_HEADER],
    )
    trade_number_cell.hyperlink = "../../../Users/example/trade"
    trade_number_cell.comment = Comment("Preserve this note.", "User")
    wb.save(path)
    wb.close()

    persisted = load_workbook(path)
    expected_views = {
        ws.title: ET.tostring(ws.views.to_tree(), encoding="unicode")
        for ws in persisted.worksheets
    }
    expected_conditional_formatting = {
        ws.title: {
            str(key.sqref): [
                ET.tostring(rule.to_tree(), encoding="unicode")
                for rule in rules
            ]
            for key, rules in ws.conditional_formatting._cf_rules.items()
        }
        for ws in persisted.worksheets
    }
    expected_data_validations = {
        ws.title: ET.tostring(
            ws.data_validations.to_tree(),
            encoding="unicode",
        )
        for ws in persisted.worksheets
    }
    expected_sheet_formats = {
        ws.title: ET.tostring(
            ws.sheet_format.to_tree(),
            encoding="unicode",
        )
        for ws in persisted.worksheets
    }
    persisted_stats_cell = persisted[STATS1_SHEET]["C7"]
    expected_stats_user_style = {
        "font": copy(persisted_stats_cell.font),
        "border": copy(persisted_stats_cell.border),
        "alignment": copy(persisted_stats_cell.alignment),
        "protection": copy(persisted_stats_cell.protection),
    }
    persisted_trade_log = persisted["Trade Log"]
    persisted_trade_number_cell = persisted_trade_log.cell(
        TRADE_LOG_DATA_START_ROW,
        _trade_log_header_map(persisted_trade_log)[
            TRADE_NUMBER_HEADER
        ],
    )
    expected_hyperlink = persisted_trade_number_cell.hyperlink.target
    expected_comment = persisted_trade_number_cell.comment.text
    persisted.close()

    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
    )
    candidate = Path(result["candidate_path"])
    refreshed = load_workbook(candidate)
    actual_views = {
        ws.title: ET.tostring(ws.views.to_tree(), encoding="unicode")
        for ws in refreshed.worksheets
        if ws.title in expected_views
    }
    actual_conditional_formatting = {
        ws.title: {
            str(key.sqref): [
                ET.tostring(rule.to_tree(), encoding="unicode")
                for rule in rules
            ]
            for key, rules in ws.conditional_formatting._cf_rules.items()
        }
        for ws in refreshed.worksheets
        if ws.title in expected_conditional_formatting
    }
    actual_data_validations = {
        ws.title: ET.tostring(
            ws.data_validations.to_tree(),
            encoding="unicode",
        )
        for ws in refreshed.worksheets
        if ws.title in expected_data_validations
    }
    actual_sheet_formats = {
        ws.title: ET.tostring(
            ws.sheet_format.to_tree(),
            encoding="unicode",
        )
        for ws in refreshed.worksheets
        if ws.title in expected_sheet_formats
    }
    actual_stats_cell = refreshed[STATS1_SHEET]["C7"]
    changed_cell = refreshed[STATS1_SHEET]["B3"]
    refreshed_trade_log = refreshed["Trade Log"]
    refreshed_trade_number_cell = refreshed_trade_log.cell(
        TRADE_LOG_DATA_START_ROW,
        _trade_log_header_map(refreshed_trade_log)[TRADE_NUMBER_HEADER],
    )
    actual_hyperlink = refreshed_trade_number_cell.hyperlink.target
    actual_comment = refreshed_trade_number_cell.comment.text
    refreshed.close()

    assert actual_views == expected_views
    assert actual_conditional_formatting == expected_conditional_formatting
    assert actual_data_validations == expected_data_validations
    assert actual_sheet_formats == expected_sheet_formats
    assert actual_stats_cell.font == expected_stats_user_style["font"]
    assert actual_stats_cell.border == expected_stats_user_style["border"]
    assert actual_stats_cell.alignment == expected_stats_user_style["alignment"]
    assert actual_stats_cell.protection == expected_stats_user_style["protection"]
    assert actual_stats_cell.number_format == "0.00%"
    assert actual_hyperlink == expected_hyperlink
    assert actual_comment == expected_comment
    assert changed_cell.value != -999
    assert (
        changed_cell.hyperlink is None
        or changed_cell.hyperlink.target
        != "../../../Users/example/stale-dashboard-link"
    )


def test_dashboard_overall_return_average_labels_and_move_durations(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][0].update({
        "open_time": "2026-05-01 09:00:00",
        "move_to_break_even_time": "2026-05-01 10:00:00",
        "move_to_profit_time": "2026-05-01 11:00:00",
    })
    out = tmp_path / "dashboard_acceptance.xlsx"
    build_master_journal_workbook(snapshot, out)
    dash = load_workbook(out, data_only=True)[STATS1_SHEET]
    assert dash["B8"].value not in (None, "")
    labels = {str(dash.cell(row, 1).value or ""): row for row in range(1, dash.max_row + 1)}
    assert labels["Min Move to Break Even"] < labels[DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL] < labels["Max Move to Break Even"]
    assert labels["Min Move to Profit"] < labels[DASHBOARD_MOVE_TO_PROFIT_LABEL] < labels["Max Move to Profit"]
    assert dash.cell(labels[DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL], 2).value == "1H 0M 0S"
    assert dash.cell(labels[DASHBOARD_MOVE_TO_PROFIT_LABEL], 2).value == "2H 0M 0S"
    for label in ("Min Move to Break Even", "Max Move to Break Even", "Min Move to Profit", "Max Move to Profit"):
        assert "EURUSD 2026-05-01" in str(dash.cell(labels[label], 2).value)
    assert all(str(dash.cell(row, 1).value or "").strip() != "Source" for row in range(1, dash.max_row + 1))


def test_mixed_currency_overall_return_uses_account_balances():
    totals = _result_percentage_totals_by_market(
        [
            {
                "row_type": "trade", "account": "OANDA LIVE", "asset_class": "fx",
                "symbol": "EURUSD", "net_profit": 100, "currency": "AUD", "result_pct": 99,
            },
            {
                "row_type": "trade", "account": "BYBIT LIVE", "asset_class": "crypto",
                "symbol": "BTCUSDT", "net_profit": 50, "currency": "USDT", "result_pct": 88,
            },
        ],
        [
            {"account_label": "OANDA LIVE", "balance": 1100, "currency": "AUD"},
            {"account_label": "BYBIT LIVE", "balance": 550, "currency": "USDT"},
        ],
    )
    assert totals["fx"]["market_return_pct"] == pytest.approx(10.0)
    assert totals["crypto"]["market_return_pct"] == pytest.approx(10.0)
    assert totals["overall"]["market_return_pct"] == pytest.approx(10.0)
    assert totals["fx"]["net_result_pct"] == pytest.approx(99.0)
    assert totals["crypto"]["net_result_pct"] == pytest.approx(88.0)
    assert totals["overall"]["net_result_pct"] == pytest.approx(187.0)


def test_net_pl_percentages_are_linear_trade_percent_sums():
    rows = [
        {"row_type": "trade", "account": "A", "asset_class": "fx", "net_profit": -30, "currency": "AUD", "result_pct": -3},
        {"row_type": "trade", "account": "B", "asset_class": "fx", "net_profit": -40, "currency": "AUD", "result_pct": -4},
        {"row_type": "trade", "account": "C", "asset_class": "fx", "net_profit": -50, "currency": "AUD", "result_pct": -5},
    ]
    balances = [
        {"account_label": "A", "balance": 970, "currency": "AUD"},
        {"account_label": "B", "balance": 960, "currency": "AUD"},
        {"account_label": "C", "balance": 950, "currency": "AUD"},
    ]
    totals = _result_percentage_totals_by_market(rows, balances)
    assert totals["overall"]["market_return_pct"] == pytest.approx(-4.0)
    assert totals["overall"]["net_result_pct"] == pytest.approx(-12.0)


def test_market_return_percentages_weight_unequal_starting_equity():
    rows = [
        {"row_type": "trade", "account": "SMALL", "asset_class": "fx", "net_profit": -10, "currency": "AUD", "result_pct": -10},
        {"row_type": "trade", "account": "LARGE", "asset_class": "fx", "net_profit": -100, "currency": "AUD", "result_pct": -100},
    ]
    balances = [
        {"account_label": "SMALL", "balance": 90, "currency": "AUD"},
        {"account_label": "LARGE", "balance": 9900, "currency": "AUD"},
    ]
    totals = _result_percentage_totals_by_market(rows, balances)
    assert totals["overall"]["market_return_pct"] == pytest.approx(-110 / 10100 * 100)
    assert totals["overall"]["net_result_pct"] == pytest.approx(-110)


def test_net_pl_percentages_convert_usdt_to_aud_with_fallback(monkeypatch):
    monkeypatch.setenv("JOURNAL_USDT_TO_AUD_FALLBACK", "1.45")
    rows = [
        {"row_type": "trade", "account": "AUD", "asset_class": "fx", "net_profit": 100, "currency": "AUD", "result_pct": 9},
        {"row_type": "trade", "account": "USDT", "asset_class": "crypto", "net_profit": 100, "currency": "USDT", "result_pct": 8},
    ]
    balances = [
        {"account_label": "AUD", "balance": 1100, "currency": "AUD"},
        {"account_label": "USDT", "balance": 1100, "currency": "USDT"},
    ]
    totals = _result_percentage_totals_by_market(rows, balances)
    assert totals["overall"]["net_result_pct"] == pytest.approx(17)
    assert totals["overall"]["market_return_pct"] == pytest.approx(((100 + 100 * 1.45) / (1000 + 1000 * 1.45)) * 100)
    assert totals["overall"]["return_unavailable_reason"] is None
    assert totals["overall"]["return_method"] == "capital_weighted_account_return_aud"


def test_stats1_net_pl_percentage_uses_trade_profit_percent_sum(tmp_path: Path):
    snapshot = {
        "items": [
            {
                "id": "fx-loss",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "asset_class": "fx",
                "symbol": "EURUSD",
                "open_time": "2026-01-01",
                "close_time": "2026-01-01",
                "net_profit": -100.0,
                "result_pct": -80.0,
                "r_multiple": -0.8,
                "analysis_balance_after_trade": 900.0,
                "currency": "AUD",
            }
        ],
        "balances": [{"account_label": "OANDA DEMO", "balance": 900.0, "currency": "AUD"}],
        "stats": {"totals": {}, "groups": {"by_market": {"overall": {}, "fx": {}, "crypto": {}}, "risk_expectancy": {}, "duration": {}, "leaders": {}}, "by_instrument": []},
    }
    out = tmp_path / "linear-net-pl.xlsx"
    build_master_journal_workbook(snapshot, out)
    stats1 = load_workbook(out, data_only=True)[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or ""): row for row in range(1, stats1.max_row + 1)}
    row = labels["Net P/L Percentage"]
    assert stats1.cell(row, 2).value == pytest.approx(-0.8)
    assert stats1.cell(row, 3).value == pytest.approx(-0.8)
    assert "Unavailable" not in str(stats1.cell(row, 2).value)


def test_streak_rows_split_count_start_end_for_stats1_and_reports(tmp_path: Path):
    snapshot = sample_snapshot()
    detail = {"start_time": "2026-05-01T00:00:00Z", "end_time": "2026-05-03T00:00:00Z"}
    snapshot["stats"]["groups"]["by_market"]["overall"]["winning_streak"] = 2
    snapshot["stats"]["groups"]["by_market"]["overall"]["longest_winning_streak"] = detail
    snapshot["stats"]["groups"]["by_market"]["fx"]["winning_streak"] = 2
    snapshot["stats"]["groups"]["by_market"]["fx"]["longest_winning_streak"] = detail
    out = tmp_path / "streak-split.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out, data_only=True)
    try:
        stats1 = wb[STATS1_SHEET]
        labels = defaultdict(list)
        for row in range(1, stats1.max_row + 1):
            labels[str(stats1.cell(row, 1).value or "")].append(row)
        row = labels["Best Win Streak"][0]
        assert stats1.cell(row, 2).value == 2
        assert isinstance(stats1.cell(row, 2).value, int)
        assert stats1.cell(row + 1, 1).value == "Start"
        assert stats1.cell(row + 2, 1).value == "End"
        assert stats1.cell(row + 1, 2).value == "2026-05-01 00:00:00"
        assert stats1.cell(row + 2, 2).value == "2026-05-03 00:00:00"
        assert _cell_font_rgb(stats1.cell(row + 1, 2)) != "9C0006"
        assert _cell_font_rgb(stats1.cell(row + 2, 2)) != "9C0006"

        yearly = wb[REPORT_YEARLY_SHEET]
        report_rows = {str(yearly.cell(r, 1).value or ""): r for r in range(1, yearly.max_row + 1)}
        year_col = next(col for col in range(2, yearly.max_column + 1) if yearly.cell(1, col).value == 2026)
        assert yearly.cell(report_rows["Best Win Streak"], year_col).value == 1
        assert yearly.cell(report_rows["Best Win Streak"] + 1, 1).value == "Start"
        assert yearly.cell(report_rows["Worst Losing Streak"] + 1, 1).value == "Start"
        assert _cell_font_rgb(yearly.cell(report_rows["Best Win Streak"] + 1, year_col)) != "9C0006"
    finally:
        wb.close()


def test_stats2_omits_as_of_and_keeps_demo_net_pl_blank(tmp_path: Path):
    out = tmp_path / "stats2-asof-style.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append({"account_label": "Bybit Demo", "balance": 10.0, "currency": "USDT"})
    snapshot["items"].append({
        "id": "demo-net-pct",
        "row_type": "trade",
        "account": "Bybit Demo",
        "symbol": "BTCUSDT",
        "result_pct": 12.5,
    })
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    try:
        stats2 = wb[STATS2_SHEET]
        headers = [str(stats2.cell(2, col).value or "") for col in range(1, stats2.max_column + 1)]
        assert headers[:5] == ["Account", "Balance", "Currency", "Risk of Ruin", "Net P/L Percentage"]
        assert "As Of" not in headers and "As of" not in headers
        demo_row = next(
            (row for row in range(3, stats2.max_row + 1) if stats2.cell(row, 1).value == "BYBIT DEMO"),
            None,
        )
        assert demo_row is not None
        assert stats2.cell(demo_row, 5).value in (None, "")
    finally:
        wb.close()


def test_symbols_latest_blank_metric_columns_populate_and_header_merges_survive():
    wb = Workbook()
    ws = wb.active
    ws.title = SYMBOLS_SHEET
    ws.freeze_panes = "B3"
    ws.auto_filter.ref = "A2:BE3"
    ws["B1"] = "Class"
    ws.merge_cells("B1:B2")
    ws["A2"] = "Symbol"
    ws["C2"] = "Trades"
    for col, label in {
        29: "1M", 30: "5M", 31: "15M", 32: "30M", 33: "1H", 34: "4H",
        35: "DAILY", 36: "WEEKLY", 37: "MONTHLY",
    }.items():
        ws.cell(2, col).value = label
    ws["AC1"] = "Timeframe"
    ws.merge_cells("AC1:AK1")
    ws["AS1"] = "Stops"
    ws["AS2"] = "Min stop %"
    ws["AT2"] = "Avg stop %"
    ws["AU2"] = "Max stop %"
    ws["AX1"] = "Targets"
    ws["AX2"] = "Min  %"
    ws["AY2"] = "Avg  %"
    ws["AZ2"] = "Max  %"
    ws["A3"] = "EURUSD"
    rows = [
        {
            "row_type": "trade", "symbol": "EURUSD", "timeframe": "1M",
            "entry_price": 1.0, "stop_loss": 0.99, "take_profit": 1.02,
        },
        {
            "row_type": "trade", "symbol": "EURUSD", "timeframe": "5M",
            "entry_price": 1.0, "stop_loss": 0.98, "take_profit": 1.03,
        },
    ]
    diagnostics = {}
    _populate_symbols_metrics_preserving_layout(ws, rows, diagnostics)
    _repair_symbols_header_merges_preserving_layout(ws, diagnostics)

    assert ws["AC3"].value == 1
    assert ws["AD3"].value == 1
    assert ws["AS3"].value == pytest.approx(0.01)
    assert ws["AT3"].value == pytest.approx(0.015)
    assert ws["AU3"].value == pytest.approx(0.02)
    assert ws["AX3"].value == pytest.approx(0.02)
    assert ws["AY3"].value == pytest.approx(0.025)
    assert ws["AZ3"].value == pytest.approx(0.03)
    merges = {str(rng) for rng in ws.merged_cells.ranges}
    assert "B1:B2" in merges
    assert "C1:C2" in merges
    assert "AC1:AK1" in merges
    assert "AC1:AC2" not in merges
    assert ws.freeze_panes == "B3"
    assert ws.auto_filter.ref == "A2:BE3"


def test_symbols_refresh_clears_stale_recommendations_for_removed_symbol():
    wb = Workbook()
    ws = wb.active
    ws.title = SYMBOLS_SHEET
    ws["A2"] = "Symbol"
    ws["B1"] = "Stops"
    ws["B2"] = STOP_RECOMMENDATION_HEADER
    ws["C1"] = "Targets"
    ws["C2"] = TARGET_RECOMMENDATION_HEADER
    ws["A3"] = "OLDPAIR"
    ws["B3"] = "Decrease stop — Recommended: 1.00%"
    ws["C3"] = "Increase target — Recommended: 2.00R"

    _populate_symbols_metrics_preserving_layout(ws, [], {})

    assert ws["B3"].value in (None, "")
    assert ws["C3"].value in (None, "")


def test_full_build_does_not_fallback_to_stale_symbol_recommendations(tmp_path: Path):
    snapshot = sample_snapshot()
    stale = snapshot["stats"]["by_instrument"][0]
    stale[STOP_RECOMMENDATION_HEADER] = "Decrease stop — Recommended: 1.00%"
    stale["stop_recommendation"] = stale[STOP_RECOMMENDATION_HEADER]
    stale[TARGET_RECOMMENDATION_HEADER] = "Increase target — Recommended: 2.00R"
    stale["target_recommendation"] = stale[TARGET_RECOMMENDATION_HEADER]
    out = tmp_path / "no-stale-symbol-fallback.xlsx"

    build_master_journal_workbook(snapshot, out)

    checked = load_workbook(out, data_only=True)
    try:
        symbols = checked[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        row = next(
            row
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
            if str(symbols.cell(row, headers["Symbol"]).value or "").strip().upper()
            == "EURUSD"
        )
        assert symbols.cell(row, headers[STOP_RECOMMENDATION_HEADER]).value in (None, "")
        assert symbols.cell(row, headers[TARGET_RECOMMENDATION_HEADER]).value in (None, "")
    finally:
        checked.close()


def test_move_to_duration_repair_uses_open_and_move_times():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for col, header in enumerate(TRADE_LOG_HEADERS, start=1):
        ws.cell(1, col, header)
    _ensure_trade_log_schema(ws)
    last_letter = get_column_letter(len(TRADE_LOG_HEADERS))
    assert ws.auto_filter.ref == f"A3:{last_letter}3"
    assert {
        str(getattr(key, "sqref", key))
        for key in ws.conditional_formatting._cf_rules
    } == {f"A4:{last_letter}4"}
    headers = _trade_log_header_map(ws)
    row = TRADE_LOG_DATA_START_ROW
    ws.cell(row, headers["Open Time"]).value = datetime(2026, 1, 1, 9, 0, 0)
    ws.cell(row, headers["Move to Break Even Time"]).value = datetime(2026, 1, 1, 10, 1, 2)
    ws.cell(row, headers["Move to Profit Time"]).value = datetime(2026, 1, 1, 8, 0, 0)
    diagnostics = {}
    assert _repair_trade_log_move_to_durations(ws, diagnostics) == 2
    assert ws.cell(row, headers["Move to Break Even Duration"]).value == 10102
    assert ws.cell(row, headers["Move to Profit Duration"]).value == 0


def test_instrument_averages_new_columns_order_formats_and_alignment(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][0].update({
        "pattern": "range", "ema": "Yes", "aths_atls": "All-Time High",
        "order_type": "Limit", "round_number": "Yes", "spiked_out": "No",
        "close_stopout": "No", "near_perfect_entry": "Yes", "near_win": "No",
        "early_close": "No", "timeframe": "1H", "move_to_break_even_duration": 3600,
        "move_to_profit_duration": 7200,
    })
    snapshot["items"].append({
        "id": "t3", "row_type": "trade", "symbol": "EURUSD", "asset_class": "fx",
        "side": "SELL", "account": "OANDA DEMO", "open_time": "2026-05-03T00:00:00Z",
        "close_time": "2026-05-03T01:00:00Z", "r_multiple": -0.3,
        "order_type": "Market", "round_number": True, "spiked_out": 1,
        "close_stopout": "Yes", "near_perfect_entry": "No", "near_win": "true",
        "early_close": "Y",
    })
    out = tmp_path / "instrument_acceptance.xlsx"
    build_master_journal_workbook(snapshot, out)
    ws = load_workbook(out)[SYMBOLS_SHEET]
    headers = [
        str(
            ws.cell(INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, col).value
            or ws.cell(INSTRUMENT_AVERAGES_GROUP_HEADER_ROW, col).value
            or ""
        )
        for col in range(1, len(INSTRUMENT_AVERAGES_HEADERS) + 1)
    ]
    expected_headers = [
        "Recommendation" if header in {STOP_RECOMMENDATION_HEADER, TARGET_RECOMMENDATION_HEADER} else header
        for header in INSTRUMENT_AVERAGES_HEADERS
    ]
    assert headers == expected_headers
    by_header = {header: index + 1 for index, header in enumerate(headers)}
    row = INSTRUMENT_AVERAGES_DATA_START_ROW
    assert ws.cell(row, by_header["Move to break even"]).value == 1
    assert ws.cell(row, by_header["Move to profit"]).value == 1
    assert ws.cell(row, by_header["Net R Multiple"]).value == pytest.approx(0.9)
    assert ws.cell(row, by_header["Net R Multiple"]).number_format == '0.000"R"'
    assert ws.cell(row, by_header["All-time highs"]).value == 1
    assert ws.cell(row, by_header["All-time lows"]).value == 0
    assert ws.cell(row, by_header["Market"]).value == 1
    assert ws.cell(row, by_header["Limit"]).value == 1
    assert ws.cell(row, by_header["Round number"]).value == 2
    assert ws.cell(row, by_header["Spiked out"]).value == 1
    assert ws.cell(row, by_header["Close stop out"]).value == 1
    assert ws.cell(row, by_header["Near perfect entry"]).value == 1
    assert ws.cell(row, by_header["Near win"]).value == 1
    assert ws.cell(row, by_header["Early close"]).value == 1
    assert ws.cell(row, by_header["Move to break even"]).font.color.rgb == "FF000000"
    assert ws.cell(row, by_header["Move to profit"]).font.color.rgb == "FF000000"
    assert all(
        ws.cell(row, col).alignment.horizontal == "left"
        for col in range(2, ws.max_column + 1)
        if ws.cell(row, col).value is not None
    )
    order_range = (
        f"{get_column_letter(by_header['Market'])}1:"
        f"{get_column_letter(by_header['Limit'])}1"
    )
    assert order_range in {str(rng) for rng in ws.merged_cells.ranges}
    assert ws.cell(1, by_header["Market"]).value == "Order"
    assert ws.freeze_panes == "B3"
    assert ws.auto_filter.ref.endswith(f"{get_column_letter(len(INSTRUMENT_AVERAGES_HEADERS))}{ws.max_row}")


def test_manual_override_roundtrip(tmp_path: Path):
    out=tmp_path/'Trading Journal.xlsx'; build_master_journal_workbook(sample_snapshot(), out)
    wb=load_workbook(out); ws=wb['Trade Log']; ws.cell(_trade_data_row(), _header_col(ws, 'Test')).value='Yes'; ws.cell(_trade_data_row(), _header_col(ws, 'Setup')).value='AAA'; wb.save(out)
    ov=read_master_journal_manual_overrides(out)
    assert ov['t1']['is_test_trade'] is True and ov['t1']['setup']=='AAA'


def test_trade_number_schema_reports_and_source_roundtrip(tmp_path: Path):
    snap = sample_snapshot()
    snap["items"][0]["trade_number"] = "C42"
    out = tmp_path / "trade_number.xlsx"
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    assert TRADE_LOG_HEADERS[0] == TRADE_NUMBER_HEADER
    assert ws["A1"].value == TRADE_NUMBER_HEADER
    assert "A1:A3" in {str(rng) for rng in ws.merged_cells.ranges}
    assert _header_col(ws, "Open Time") == 2
    assert ws.cell(_trade_data_row(), _header_col(ws, TRADE_NUMBER_HEADER)).value == "C42"
    assert ws.cell(_trade_data_row(), _header_col(ws, TRADE_NUMBER_HEADER)).number_format == "@"
    row_id_col = _header_col(ws, "Row ID")
    assert row_id_col == len(TRADE_LOG_HEADERS)
    assert ws.column_dimensions[get_column_letter(row_id_col)].hidden is True
    assert wb.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(wb)[len(SHEET_ORDER):] == expected_report_sheet_names(snap)
    yearly = wb[REPORT_YEARLY_SHEET]
    assert yearly["B1"].value == 2018
    assert yearly.cell(1, yearly.max_column).value >= 2026
    assert [yearly.cell(row, 1).value for row in range(2, 2 + len(REPORT_METRIC_LABELS))] == REPORT_METRIC_LABELS
    assert yearly["B7"].number_format == "0.00%"
    avg_r_row = REPORT_METRIC_LABELS.index("R expectancy") + 2
    assert yearly.cell(avg_r_row, 2).number_format == '0.000"R"'
    duration_row = REPORT_METRIC_LABELS.index("Shortest (DD:HH:MM:SS)") + 2
    assert yearly.cell(duration_row, 2).number_format == "General"
    year_sheet = wb["2026"]
    assert year_sheet["B1"].value == "January"
    assert year_sheet["M1"].value == "December"
    assert wb["2018"]["B1"].value == "May"
    assert wb["2018"]["I1"].value == "December"
    wb.close()
    parsed = read_master_journal_source(out)
    assert parsed["items"][0]["trade_number"] == "C42"


def test_old_current_two_row_trade_log_migrates_with_trade_number_leftmost():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for col, header in enumerate(TRADE_LOG_HEADERS_V1, start=1):
        if header in MOVE_TO_FIELD_MAP:
            continue
        visible_header = "Recommendation" if header in {STOP_RECOMMENDATION_HEADER, TARGET_RECOMMENDATION_HEADER} else header
        ws.cell(1, col, visible_header)
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    for label, headers in (("Move to Break-Even", list(MOVE_TO_FIELD_MAP)[:5]), ("Move to Profit", list(MOVE_TO_FIELD_MAP)[5:])):
        cols = [TRADE_LOG_HEADERS_V1.index(header) + 1 for header in headers]
        ws.merge_cells(start_row=1, start_column=min(cols), end_row=1, end_column=max(cols))
        ws.cell(1, min(cols), label)
        for idx, col in enumerate(cols):
            ws.cell(2, col, ["Time", "Duration", "Trigger Price", "Distance From Entry %", "Distance From Exit %"][idx])
    ws.cell(3, TRADE_LOG_HEADERS_V1.index("Open Time") + 1, "2026-01-01")
    ws.cell(3, TRADE_LOG_HEADERS_V1.index("Row ID") + 1, "old-row")
    _ensure_trade_log_schema(ws)
    assert ws["A1"].value == TRADE_NUMBER_HEADER
    assert ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, TRADE_NUMBER_HEADER)).value in (None, "")
    assert ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, "Open Time")).value == "2026-01-01"
    assert ws.cell(TRADE_LOG_DATA_START_ROW, _header_col(ws, "Row ID")).value == "old-row"
    assert _header_col(ws, "Row ID") == len(TRADE_LOG_HEADERS)
    assert ws.auto_filter.ref == f"A3:{get_column_letter(len(TRADE_LOG_HEADERS))}4"


def test_current_pnl_calendar_layout_freezes_months_and_left_axis():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "P&L Calendar"
    for col, month in enumerate(["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], start=3):
        ws.cell(1, col, month)
    ws.merge_cells("A2:A3")
    ws["A2"] = 2026
    ws["B2"] = "P/L %"
    ws["B3"] = "Total Trades"
    _ensure_pnl_calendar_freeze_panes(ws)
    assert ws.freeze_panes == "C2"


def test_transposed_pnl_calendar_layout_freezes_months_and_years():
    wb = Workbook()
    ws = wb.active
    ws.title = "P&L Calendar"
    ws["A1"] = "Month"
    ws["B1"] = 2026
    ws["A2"] = "January"
    ws["B2"] = "1.00%, 1 trade"

    _ensure_pnl_calendar_freeze_panes(ws)

    assert ws.freeze_panes == "B2"


def test_pre_move_schema_migrates_stop_out_value_and_hides_row_id():
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for col, header in enumerate(PRE_MOVE_TRADE_LOG_HEADERS, start=1):
        ws.cell(1, col, header)
    ws.cell(2, PRE_MOVE_TRADE_LOG_HEADERS.index("Stop Out") + 1, "Yes")
    ws.cell(2, PRE_MOVE_TRADE_LOG_HEADERS.index("Row ID") + 1, "row-1")
    _ensure_trade_log_schema(ws)
    assert ws.cell(_trade_data_row(), _header_col(ws, "Close Stopout")).value == "Yes"
    assert ws.cell(_trade_data_row(), _header_col(ws, "Row ID")).value == "row-1"
    last_letter = get_column_letter(len(TRADE_LOG_HEADERS))
    assert get_column_letter(_header_col(ws, "Row ID")) == last_letter
    assert ws.column_dimensions[last_letter].hidden is True
    assert ws.auto_filter.ref == f"A3:{last_letter}4"


def test_trade_log_three_row_umbrella_headers_and_filter(tmp_path: Path):
    out = tmp_path / "three_row_headers.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    header_map = _trade_log_header_map(ws)
    be_cols = [header_map[h] for h in list(MOVE_TO_FIELD_MAP.keys())[:5]]
    profit_cols = [header_map[h] for h in list(MOVE_TO_FIELD_MAP.keys())[5:]]
    be_range = f"{get_column_letter(min(be_cols))}1:{get_column_letter(max(be_cols))}1"
    profit_range = f"{get_column_letter(min(profit_cols))}1:{get_column_letter(max(profit_cols))}1"
    assert be_range in {str(rng) for rng in ws.merged_cells.ranges}
    assert profit_range in {str(rng) for rng in ws.merged_cells.ranges}
    assert ws.cell(1, min(be_cols)).value == "Move to Break-Even"
    assert ws.cell(1, min(profit_cols)).value == "Move to Profit"
    merged = {str(rng) for rng in ws.merged_cells.ranges}
    for col, header in enumerate(TRADE_LOG_HEADERS, start=1):
        if header not in MOVE_TO_FIELD_MAP:
            letter = get_column_letter(col)
            assert f"{letter}1:{letter}3" in merged
            expected_header = "Recommendation" if header in {"Stop Loss Recommendation", "Target Recommendation"} else header
            assert ws.cell(1, col).value == expected_header
            assert ws.cell(2, col).value is None
            assert ws.cell(3, col).value is None
            assert ws.cell(1, col).alignment.horizontal == "left"
            assert ws.cell(1, col).alignment.vertical == "center"
    expected = ["Time", "Duration", "Trigger Price", "Distance From Entry %", "Distance From Exit %"]
    assert [ws.cell(2, col).value for col in be_cols] == expected
    assert [ws.cell(2, col).value for col in profit_cols] == expected
    for col in be_cols + profit_cols:
        letter = get_column_letter(col)
        assert f"{letter}2:{letter}3" in merged
    assert ws.freeze_panes == "A4"
    last_letter = get_column_letter(len(TRADE_LOG_HEADERS))
    assert ws.auto_filter.ref == f"A3:{last_letter}{ws.max_row}"
    assert ws.cell(4, _header_col(ws, "Row ID")).value == "t1"
    assert ws.column_dimensions[last_letter].hidden is True
    for row in range(1, TRADE_LOG_HEADER_ROWS + 1):
        for col in range(1, len(TRADE_LOG_HEADERS) + 1):
            if ws.cell(row, col).__class__.__name__ == "MergedCell":
                continue
            assert _cell_fill_rgb(ws.cell(row, col)) == ""
    pattern_validations = _validation_for_col(ws, get_column_letter(_header_col(ws, "Pattern")))
    assert any(dv.formula1 == '"range,channel"' and dv.allow_blank for dv in pattern_validations)
    wb.close()



def test_duplicate_two_row_headers_migrate_to_vertical_merges_without_losing_rows(tmp_path: Path):
    out = tmp_path / "duplicate_headers.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    before_ids = [ws.cell(row, _header_col(ws, "Row ID")).value for row in range(4, ws.max_row + 1)]
    for merged in list(ws.merged_cells.ranges):
        if merged.min_row <= 2 and merged.max_row <= 3:
            ws.unmerge_cells(str(merged))
    for col, header in enumerate(TRADE_LOG_HEADERS, start=1):
        if header not in MOVE_TO_FIELD_MAP:
            ws.cell(2, col).value = "Recommendation" if header in {STOP_RECOMMENDATION_HEADER, TARGET_RECOMMENDATION_HEADER} else header
    ws.delete_rows(3, 1)
    _ensure_trade_log_schema(ws)
    after_ids = [ws.cell(row, _header_col(ws, "Row ID")).value for row in range(4, ws.max_row + 1)]
    assert after_ids == before_ids
    assert _trade_log_header_map(ws) == {header: col for col, header in enumerate(TRADE_LOG_HEADERS, start=1)}
    assert all(ws.cell(2, col).value is None for col, header in enumerate(TRADE_LOG_HEADERS, start=1) if header not in MOVE_TO_FIELD_MAP)
    assert ws.freeze_panes == "A4"
    last_letter = get_column_letter(len(TRADE_LOG_HEADERS))
    assert ws.auto_filter.ref == f"A3:{last_letter}{ws.max_row}"
    assert ws.column_dimensions[last_letter].hidden is True
    wb.close()


def test_dashboard_build_includes_canonical_move_duration_rows(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][0].update({
        "move_to_break_even_duration": 3600,
        "move_to_profit_time": "2026-01-01 02:00:00",
        "open_time": "2026-01-01 00:00:00",
    })
    out = tmp_path / "canonical_dashboard_rows.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    dash = wb[STATS1_SHEET]
    labels = {str(dash.cell(row, 1).value or ""): row for row in range(1, dash.max_row + 1)}
    assert DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL in labels
    assert DASHBOARD_MOVE_TO_PROFIT_LABEL in labels
    break_even_row = labels[DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL]
    profit_row = labels[DASHBOARD_MOVE_TO_PROFIT_LABEL]
    assert labels["Min Move to Break Even"] + 1 == break_even_row
    assert labels["Max Move to Break Even"] == break_even_row + 1
    assert "EURUSD" in str(dash.cell(labels["Min Move to Break Even"], 2).value)
    assert "EURUSD" in str(dash.cell(labels["Max Move to Break Even"], 2).value)
    assert labels["Min Move to Profit"] + 1 == profit_row
    assert labels["Max Move to Profit"] == profit_row + 1
    assert all(str(dash.cell(row, 1).value or "").strip() != "Source" for row in range(1, dash.max_row + 1))
    for value_col in (2, 3, 4):
        assert dash.cell(break_even_row, value_col).number_format == "General"
        assert dash.cell(profit_row, value_col).number_format == "General"
    wb.close()


def test_data_only_update_inserts_missing_dashboard_move_rows_and_preserves_metrics(tmp_path: Path):
    from openpyxl import Workbook

    path = tmp_path / "missing_move_rows.xlsx"
    wb = Workbook()
    dash = wb.active
    dash.title = "Dashboard"
    wb.create_sheet("Trade Log")
    wb.create_sheet("Instrument Averages")
    wb.create_sheet("P&L Calendar")
    dash["B1"] = "Overall"
    dash["C1"] = "FX"
    dash["D1"] = "Crypto"
    dash["F1"] = "Account Balances"
    dash["F2"] = "Account"
    dash["G2"] = "Balance"
    dash["H2"] = "Currency"
    dash["F11"] = "Instrument leaders"
    dash["F12"] = "Metric"
    dash["G12"] = "Symbol"
    dash["H12"] = "Wins"
    dash["I12"] = "Losses"
    dash["J12"] = "Trades"
    dash["A2"] = "Trades"
    dash["A18"] = "Avg duration (DD:HH:MM:SS)"
    dash["A19"] = "Max loss %"
    dash["A35"] = "Winners"
    dash["A40"] = "Losers"
    dash["A45"] = "Drawdown"
    for cell in (dash["B18"], dash["C18"], dash["D18"]):
        cell.number_format = r'00\:00\:00\:00'
    dash.row_dimensions[18].height = 27
    _ensure_trade_log_headers(wb)
    trade = wb["Trade Log"]
    trade.cell(_trade_data_row(), _header_col(trade, "Row ID")).value = "move-1"
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Break Even Duration")).value = 10000
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Break Even Duration")).number_format = r'00\:00\:00\:00'
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Profit Time")).value = "2026-05-01 11:00:00"
    wb.save(path)
    wb.close()

    snapshot = {
        "items": [{
            "id": "move-1", "row_type": "trade", "account": "BYBIT", "asset_class": "crypto",
            "symbol": "BTCUSDT", "open_time": "2026-05-01 09:00:00", "close_time": "2026-05-01 12:00:00",
        }],
        "stats": {
            "totals": {"trades": 1},
            "groups": {
                "by_market": {"overall": {"trades": 1}, "fx": {"trades": 0}, "crypto": {"trades": 1}},
                "risk_expectancy": {}, "leaders": {}, "duration": {},
            },
        },
        "balances": [],
    }
    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    assert result["diagnostics"]["inserted_dashboard_metric_rows"] == [
        DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL,
        DASHBOARD_MOVE_TO_PROFIT_LABEL,
        "Avg winning trade duration",
        "Avg losing trade duration",
    ]
    Path(result["candidate_path"]).replace(path)
    wb = load_workbook(path)
    dash = wb[STATS1_SHEET]
    labels = {str(dash.cell(row, 1).value or ""): row for row in range(1, dash.max_row + 1)}
    break_even_row = labels[DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL]
    profit_row = labels[DASHBOARD_MOVE_TO_PROFIT_LABEL]
    assert labels["Avg winning trade duration"] == 19
    assert labels["Avg losing trade duration"] == 20
    assert break_even_row == 21
    assert profit_row == 22
    assert labels["Max loss %"] == 23
    assert labels["Winners"] == 39
    assert dash.cell(break_even_row, 2).value == "1H 0M 0S"
    assert dash.cell(break_even_row, 4).value == "1H 0M 0S"
    assert dash.cell(profit_row, 2).value == "2H 0M 0S"
    assert dash.cell(profit_row, 4).value == "2H 0M 0S"
    assert dash.cell(2, 2).value == 1
    assert dash.row_dimensions[break_even_row].height == 14.5
    assert dash.cell(break_even_row, 2).number_format == "General"
    trade = wb["Trade Log"]
    merged = {str(rng) for rng in trade.merged_cells.ranges}
    be_range, profit_range = _move_group_ranges(trade)
    assert "A1:A3" in merged and be_range in merged and profit_range in merged
    assert trade.freeze_panes == "A4"
    wb.close()


def test_dashboard_manual_move_rows_survive_and_populate_by_label(tmp_path: Path):
    from openpyxl import Workbook
    from openpyxl.styles import Border, Side

    path = tmp_path / "manual_move_metrics.xlsx"
    wb = Workbook()
    dash = wb.active
    dash.title = "Dashboard"
    wb.create_sheet("Trade Log")
    wb.create_sheet("Instrument Averages")
    wb.create_sheet("P&L Calendar")
    dash["A1"] = "Metric"
    dash["B1"] = "Overall"
    dash["C1"] = "FX"
    dash["D1"] = "Crypto"
    dash["G1"] = "Winners"
    dash["G8"] = "Losers"
    dash["G14"] = "Drawdown"
    dash["M1"] = "Instrument leaders"
    dash["T1"] = "Account Balances"
    dash["T2"] = "Account"
    dash["U2"] = "Balance"
    dash["V2"] = "Currency"
    dash["W2"] = "As Of"
    dash["A2"] = "Move to Break Even (DD:HH:MM:SS)"
    dash["A3"] = "Move to Profit (DD:HH:MM:SS)"
    dash["A4"] = "Trades"
    dash["A2"].fill = PatternFill("solid", fgColor="ABCDEF")
    label_font = copy(dash["A2"].font)
    label_font.bold = True
    dash["A2"].font = label_font
    dash["A2"].border = Border(bottom=Side(style="thick", color="123456"))
    dash.row_dimensions[2].height = 31
    _ensure_trade_log_headers(wb)
    trade = wb["Trade Log"]
    trade.cell(_trade_data_row(), _header_col(trade, "Row ID")).value = "move-1"
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Break Even Duration")).value = 10000
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Break Even Duration")).number_format = r'00\:00\:00\:00'
    trade.cell(_trade_data_row(), _header_col(trade, "Move to Profit Time")).value = "2026-05-01 11:00:00"
    wb.save(path)
    wb.close()

    snapshot = {
        "items": [{
            "id": "move-1", "row_type": "trade", "account": "BYBIT", "asset_class": "crypto",
            "symbol": "BTCUSDT", "open_time": "2026-05-01 09:00:00", "close_time": "2026-05-01 12:00:00",
        }],
        "stats": {
            "totals": {"trades": 1},
            "groups": {
                "by_market": {"overall": {"trades": 1}, "fx": {"trades": 0}, "crypto": {"trades": 1}},
                "risk_expectancy": {}, "leaders": {}, "duration": {},
            },
        },
        "balances": [],
    }
    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    wb = load_workbook(path)
    dash = wb[STATS1_SHEET]
    assert dash["A2"].value == DASHBOARD_MOVE_TO_BREAK_EVEN_LABEL
    assert dash["A3"].value == DASHBOARD_MOVE_TO_PROFIT_LABEL
    assert dash["B2"].value == "1H 0M 0S"
    assert dash["D2"].value == "1H 0M 0S"
    assert dash["B3"].value == "2H 0M 0S"
    assert dash["D3"].value == "2H 0M 0S"
    assert dash["B4"].value == 1 and dash["D4"].value == 1
    assert dash["A2"].fill.patternType is None
    assert dash["A2"].font.bold is True
    assert dash["A2"].border.bottom.style == "thick"
    assert dash["A2"].alignment.horizontal == "left"
    assert dash.row_dimensions[2].height == 14.5
    wb.close()

def test_schema_migration_preserves_trade_and_derived_sheet_content(tmp_path: Path):
    out = tmp_path / "preserve_content.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    # Convert the generated sheet back to the pre-move flat schema to exercise migration.
    data = [[ws.cell(row, _header_col(ws, header)).value for header in PRE_MOVE_TRADE_LOG_HEADERS if header != "Close" and header != "Stop Out"] for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)]
    wb.close()

    from openpyxl import Workbook
    legacy = Workbook()
    legacy.remove(legacy.active)
    for name in ["Dashboard", "Trade Log", "Instrument Averages", "P&L Calendar"]:
        legacy.create_sheet(name)
    trade = legacy["Trade Log"]
    for col, header in enumerate(PRE_MOVE_TRADE_LOG_HEADERS, start=1):
        trade.cell(1, col, header)
    for row_idx, source in enumerate(data, start=2):
        source_map = {header: value for header, value in zip([h for h in PRE_MOVE_TRADE_LOG_HEADERS if h not in {"Close", "Stop Out"}], source)}
        for col, header in enumerate(PRE_MOVE_TRADE_LOG_HEADERS, start=1):
            trade.cell(row_idx, col, source_map.get(header, "Yes" if header == "Stop Out" else None))
    legacy["Instrument Averages"].append(["Symbol", "Trades"])
    legacy["Instrument Averages"].append(["EURUSD", 2])
    legacy["P&L Calendar"]["C1"] = "January"
    legacy["P&L Calendar"]["A2"] = 2026
    legacy["P&L Calendar"]["B2"] = "P/L %"
    legacy["P&L Calendar"]["C2"] = 0.01
    before_trade_rows = trade.max_row - 1
    before_instrument = legacy["Instrument Averages"]["A2"].value
    before_calendar = legacy["P&L Calendar"]["C2"].value
    _ensure_trade_log_schema(trade)
    assert trade.max_row - TRADE_LOG_HEADER_ROWS == before_trade_rows
    assert legacy["Instrument Averages"]["A2"].value == before_instrument
    assert legacy["P&L Calendar"]["C2"].value == before_calendar
    assert all(trade.cell(row, _header_col(trade, "Row ID")).value for row in range(TRADE_LOG_DATA_START_ROW, trade.max_row + 1))
    legacy.close()


def test_data_only_update_aborts_before_wiping_populated_sheets(tmp_path: Path):
    path = tmp_path / "no_wipe.xlsx"
    build_master_journal_workbook(sample_snapshot(), path)
    empty_snapshot = {
        "items": [],
        "stats": {"totals": {}, "groups": {"by_market": {"overall": {}, "fx": {}, "crypto": {}}, "risk_expectancy": {}, "leaders": {}, "duration": {}}},
        "balances": [],
    }
    with pytest.raises(RuntimeError, match="would be wiped"):
        update_master_journal_workbook_data_only(path, empty_snapshot)

def test_calendar_month_conditional_formatting_rows(tmp_path: Path):
    snap=sample_snapshot()
    snap['items']=[
        {'id':'p','row_type':'trade','account':'A','open_time':'2026-05-01','close_time':'2026-05-01','net_profit':10,'result_pct':1.2,'is_test_trade':False},
        {'id':'n','row_type':'trade','account':'A','open_time':'2026-06-01','close_time':'2026-06-01','net_profit':-5,'result_pct':-0.4,'is_test_trade':False},
    ]
    out=tmp_path/'Trading Journal.xlsx'; build_master_journal_workbook(snap,out); wb=load_workbook(out)
    cal=wb['P&L Calendar']
    year_col = next(
        col
        for col in range(2, cal.max_column + 1)
        if int(cal.cell(1, col).value or 0) == 2026
    )
    month_rows = {
        str(cal.cell(row, 1).value or ""): row
        for row in range(2, cal.max_row + 1)
    }
    may=cal.cell(month_rows["May"], year_col)
    jun=cal.cell(month_rows["June"], year_col)
    mar=cal.cell(month_rows["March"], year_col)
    assert may.value == "1.20%, R N/A, 1 trade"
    assert jun.value == "-0.40%, R N/A, 1 trade"
    assert _cell_fill_rgb(may) == PROFIT_FILL
    assert _cell_fill_rgb(jun) == LOSS_FILL
    assert _cf_ranges(cal) == []
    assert cal.freeze_panes == "B2"
    for c in range(1, cal.max_column + 1):
        assert cal.cell(1, c).font.bold is True
    assert mar.value in ('', None)
    assert _cell_fill_rgb(mar) == ""
    assert not any(str(cal.cell(row, 1).value or "").endswith(" Trades") for row in range(2, cal.max_row + 1))


def test_calendar_data_only_update_clears_blank_month_fill(tmp_path: Path):
    snap = sample_snapshot()
    snap["items"] = [
        {"id": "may", "row_type": "trade", "account": "A", "open_time": "2026-05-01", "close_time": "2026-05-01", "net_profit": 10, "result_pct": 1.2, "is_test_trade": False},
    ]
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    cal = wb["P&L Calendar"]
    _calendar_month_cell(cal, 2026, "March").fill = PatternFill("solid", fgColor="E5E7EB")
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    Path(result["candidate_path"]).replace(out)

    checked = load_workbook(out)
    try:
        mar = _calendar_month_cell(checked["P&L Calendar"], 2026, "March")
        assert mar.value in ("", None)
        assert _cell_fill_rgb(mar) == ""
    finally:
        checked.close()



def test_no_equity_curve_sheet(tmp_path: Path):
    out=tmp_path/'m.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    assert 'Equity Curve' not in wb.sheetnames

def test_unanchored_account_does_not_fabricate_equity(tmp_path: Path):
    s=sample_snapshot()
    s['items']=[
        {'id':'u1','row_type':'trade','account':'U','open_time':'2026-05-01','close_time':'2026-05-01','net_profit':10},
        {'id':'u2','row_type':'trade','account':'U','open_time':'2026-05-02','close_time':'2026-05-02','net_profit':5},
    ]
    out=tmp_path/'u.xlsx'; build_master_journal_workbook(s,out); wb=load_workbook(out)
    ws=wb['Trade Log']
    assert ws.cell(_trade_data_row(), _header_col(ws, 'Balance After')).value in ('', None)
    assert ws.cell(4, _header_col(ws, 'Balance After')).value in ('', None)


def test_trade_log_hidden_row_id_and_unsorted_override(tmp_path: Path):
    out=tmp_path/'Trading Journal.xlsx'; build_master_journal_workbook(sample_snapshot(), out)
    wb=load_workbook(out); ws=wb['Trade Log']
    headers=[ws.cell(1,c).value for c in range(1,ws.max_column+1)]
    assert '__row_id' not in headers
    assert ws.max_column == len(TRADE_LOG_HEADERS)
    assert ws.cell(_trade_data_row(), 1).comment is None
    ws.cell(_trade_data_row(), _header_col(ws, 'Test')).value='Yes'; ws.cell(_trade_data_row(), _header_col(ws, 'Setup')).value='setup-x'; wb.save(out)
    ov=read_master_journal_manual_overrides(out)
    assert ov["t1"]["is_test_trade"] is True
    assert ov["t1"]["setup"] == "setup-x"
    assert len(ws.conditional_formatting) > 0
    assert ws.cell(_trade_data_row(), _header_col(ws, "Profit %")).number_format == "0.00%"
    assert ws.cell(_trade_data_row(), 1).comment is None
    assert ws.cell(_trade_data_row(), _header_col(ws, "Profit %")).value in (0.023, -0.011)


def test_legacy_comment_row_id_preferred_over_trade_meta_after_row_move(tmp_path: Path):
    out=tmp_path/'legacy.xlsx'; build_master_journal_workbook(sample_snapshot(), out)
    wb=load_workbook(out); ws=wb['Trade Log']
    from openpyxl.comments import Comment
    ws["A4"].comment = Comment("row_id:t1", "legacy")
    ws["A5"].comment = Comment("row_id:t2", "legacy")
    for c in range(1, ws.max_column+1):
        ws.cell(4,c).value, ws.cell(5,c).value = ws.cell(5,c).value, ws.cell(4,c).value
    # stale _Trade Meta row mapping now conflicts with moved comments
    ws.cell(_trade_data_row(), _header_col(ws, "Setup")).value = "moved-comment-target"
    wb.save(out)
    ov=read_master_journal_manual_overrides(out)
    assert ov["t1"]["setup"] == "moved-comment-target"

def test_balance_after_resolution_and_duration_display(tmp_path: Path):
    s=sample_snapshot()
    s['items'] = [
        {'id':'t1','row_type':'trade','account':'A','open_time':'2026-05-01','close_time':'2026-05-01','net_profit':10,'analysis_balance_after_trade':100,'trade_duration_seconds':41},
        {'id':'t2','row_type':'trade','account':'A','open_time':'2026-05-02','close_time':'2026-05-02','net_profit':5,'trade_duration_seconds':303},
        {'id':'t3','row_type':'trade','account':'B','open_time':'2026-05-01','close_time':'2026-05-01','net_profit':3,'trade_duration_seconds':3661},
    ]
    out=tmp_path/'m3.xlsx'; build_master_journal_workbook(s,out); wb=load_workbook(out)
    ws=wb['Trade Log']
    assert ws.cell(_trade_data_row(), _header_col(ws, 'Balance After')).value == 100
    assert ws.cell(5, _header_col(ws, 'Balance After')).value == 105
    assert ws.cell(6, _header_col(ws, 'Balance After')).value in ("", None)
    assert ws.cell(1, _header_col(ws, 'Trade Duration (DD:HH:MM:SS)')).value == 'Trade Duration (DD:HH:MM:SS)'
    assert ws.cell(_trade_data_row(), _header_col(ws, 'Trade Duration (DD:HH:MM:SS)')).value == "41S"
    assert ws.cell(5, _header_col(ws, 'Trade Duration (DD:HH:MM:SS)')).value == "5M 3S"
    assert ws.cell(_trade_data_row(), _header_col(ws, 'Trade Duration (DD:HH:MM:SS)')).number_format == "General"
    inst=wb[SYMBOLS_SHEET]
    inst_headers = _instrument_averages_header_map(inst)
    for header in ("Shortest duration (DD:HH:MM:SS)", "Avg duration (DD:HH:MM:SS)", "Longest duration (DD:HH:MM:SS)"):
        assert _parse_duration_text(inst.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, inst_headers[header]).value) is not None
        assert inst.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, inst_headers[header]).number_format == "General"


def test_pepperstone_balance_fallback_does_not_cross_replacement_account_identity():
    legacy_zero = {
        "id": "legacy-pepperstone-zero", "row_type": "cashflow", "account": "PEPPERSTONE DEMO",
        "close_time": "2022-12-16T00:05:04", "cashflow_new_balance": 0.0,
        "currency": "AUD",
    }
    current_first = {
        "id": "pepperstone_mt5:current:position:7001", "row_type": "trade",
        "account": "PEPPERSTONE DEMO", "close_time": "2026-09-30T07:05:00",
        "analysis_balance_after_trade": 50018.03, "net_profit": 18.03, "currency": "AUD",
        "raw_refs": {"account_fingerprint": "current"},
    }
    current_second = {
        "id": "pepperstone_mt5:current:position:7002", "row_type": "trade",
        "account": "PEPPERSTONE DEMO", "close_time": "2026-09-30T08:05:00",
        "net_profit": 18.03, "currency": "AUD",
        "raw_refs": {"account_fingerprint": "current"},
    }
    resolved = mjw._resolved_all_trade_balances([legacy_zero, current_first, current_second])
    assert resolved["1"] == pytest.approx(50018.03)
    assert resolved["2"] == pytest.approx(50036.06)
    projected = mjw._trade_log_row_values(current_second, resolved_balance=resolved["2"])
    assert projected["Balance After"] == pytest.approx(50036.06)

def test_sheet_order_and_hidden_meta(tmp_path: Path):
    out=tmp_path/'x.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    assert 'Diagnostics' not in SHEET_ORDER
    assert wb.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(wb)[len(SHEET_ORDER):] == expected_report_sheet_names(sample_snapshot())
    assert '_Trade Meta' not in wb.sheetnames
    assert len(wb[STATS1_SHEET].conditional_formatting) == 0
    assert len(wb[SYMBOLS_SHEET].conditional_formatting) > 0
    assert len(wb["P&L Calendar"].conditional_formatting) == 0
    assert _cell_fill_rgb(_calendar_month_cell(wb["P&L Calendar"], 2026, "May")) == PROFIT_FILL


def test_trade_log_preserves_explicit_bybit_execution_row_id(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    snap["items"] = [
        {
            "id": "bybit:demo:execution:BTCUSDT:E1",
            "row_type": "trade",
            "source": "bybit_execution_history",
            "account": "Bybit Demo",
            "account_label": "Bybit Demo",
            "symbol": "BTCUSDT",
            "side": "Buy",
            "open_time": "2026-05-19T01:13:00+10:00",
            "close_time": "2026-05-19T01:13:00+10:00",
            "qty": 0.1,
            "entry_price": 100000.0,
            "exit_price": 100000.0,
            "commission": 0.01,
            "net_profit": None,
            "currency": "USDT",
            "asset_class": "crypto",
        }
    ]
    build_master_journal_workbook(snap, out)
    ws = load_workbook(out)["Trade Log"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    rid_col = headers.index("Row ID") + 1
    assert ws.cell(_trade_data_row(), rid_col).value == "bybit:demo:execution:BTCUSDT:E1"

def test_update_data_only_migrates_legacy_all_trades_and_removes_trade_meta(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    wb["Trade Log"].title = "All Trades"
    meta = wb.create_sheet("_Trade Meta")
    meta.sheet_state = "hidden"
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    assert result["diagnostics"].get("migrated_trade_log_sheet") is True
    assert result["diagnostics"].get("removed_legacy_trade_meta") is True
    candidate = Path(result["candidate_path"])
    candidate.replace(out)

    migrated = load_workbook(out)
    assert migrated.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(migrated)[len(SHEET_ORDER):] == expected_report_sheet_names(snap)
    assert "All Trades" not in migrated.sheetnames
    assert "_Trade Meta" not in migrated.sheetnames
    migrated.close()

def _symbols_sheet_view_snapshot(ws) -> dict:
    pane = ws.sheet_view.pane
    def selection_state(selection) -> dict:
        active_cell = selection.activeCell
        sqref = str(selection.sqref or "")
        if selection.pane in {"topRight", "bottomLeft"} and active_cell in (None, "A1") and sqref in ("", "A1"):
            active_cell = None
            sqref = ""
        return {"pane": selection.pane, "activeCell": active_cell, "sqref": sqref}

    return {
        "freeze_panes": ws.freeze_panes,
        "pane": {
            "xSplit": pane.xSplit,
            "ySplit": pane.ySplit,
            "topLeftCell": pane.topLeftCell,
            "activePane": pane.activePane,
            "state": pane.state,
        },
        "selection": [
            selection_state(selection)
            for selection in ws.sheet_view.selection
        ],
    }


def test_update_data_only_repairs_symbols_freeze_pane_and_canonical_selections(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    symbols = wb[SYMBOLS_SHEET]
    symbols.freeze_panes = "B40"
    symbols.sheet_view.selection = [
        Selection(pane="topRight", activeCell=None, sqref=None),
        Selection(pane="bottomLeft", activeCell=None, sqref=None),
        Selection(pane="bottomRight", activeCell="A1", sqref="A1"),
        Selection(pane="bottomLeft", activeCell="A1", sqref="A1"),
        Selection(pane="bottomRight", activeCell="A1", sqref="A1"),
        Selection(pane="bottomLeft", activeCell="A1", sqref="A1"),
        Selection(pane="bottomRight", activeCell="G62", sqref="G62"),
    ]
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    assert result["diagnostics"].get("repaired_symbols_freeze_pane") is True
    Path(result["candidate_path"]).replace(out)

    repaired = load_workbook(out)
    view = _symbols_sheet_view_snapshot(repaired[SYMBOLS_SHEET])
    assert view["freeze_panes"] == "B3"
    assert view["pane"] == {
        "xSplit": 1.0,
        "ySplit": 2.0,
        "topLeftCell": "B3",
        "activePane": "bottomRight",
        "state": "frozen",
    }
    assert view["selection"] == [
        {"pane": "topRight", "activeCell": None, "sqref": ""},
        {"pane": "bottomLeft", "activeCell": None, "sqref": ""},
        {"pane": "bottomRight", "activeCell": "A1", "sqref": "A1"},
    ]
    assert "G62" not in {item["activeCell"] for item in view["selection"]}
    _ensure_symbols_freeze_panes(repaired[SYMBOLS_SHEET], {})
    second_view = _symbols_sheet_view_snapshot(repaired[SYMBOLS_SHEET])
    assert second_view == view
    repaired.save(out)
    repaired.close()

    second = update_master_journal_workbook_data_only(out, snap)
    assert second["ok"] is True
    Path(second["candidate_path"]).replace(out)
    reloaded = load_workbook(out)
    assert _symbols_sheet_view_snapshot(reloaded[SYMBOLS_SHEET]) == view
    assert reloaded.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(reloaded)[len(SHEET_ORDER):] == expected_report_sheet_names(snap)
    assert "_Trade Meta" not in reloaded.sheetnames
    assert "All Trades" not in reloaded.sheetnames
    reloaded.close()


def test_update_data_only_expands_symbols_filter_for_preserved_manual_rows(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb[SYMBOLS_SHEET]
    manual_col = ws.max_column + 1
    manual_row = ws.max_row + 5
    ws.cell(INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, manual_col).value = "Manual Metric"
    ws.cell(manual_row, manual_col).value = "Keep"
    ws.auto_filter.ref = (
        f"A{INSTRUMENT_AVERAGES_FILTER_HEADER_ROW}:"
        f"{get_column_letter(manual_col)}{INSTRUMENT_AVERAGES_DATA_START_ROW}"
    )
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)

    repaired = load_workbook(out)
    try:
        ws = repaired[SYMBOLS_SHEET]
        assert ws.cell(manual_row, manual_col).value == "Keep"
        _min_col, _min_row, max_col, max_row = range_boundaries(ws.auto_filter.ref)
        assert max_col >= manual_col
        assert max_row >= manual_row
    finally:
        repaired.close()


def test_update_data_only_survivor_guard_fails_when_row_id_header_missing(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    headers = [str(ws.cell(1, c).value or "") for c in range(1, ws.max_column + 1)]
    ridx = headers.index("Row ID") + 1
    ws.cell(1, ridx).value = "Row ID Removed"
    wb.save(out)
    wb.close()
    with pytest.raises(RuntimeError, match="Trade Log headers cannot be migrated safely"):
        update_master_journal_workbook_data_only(out, snap, expected_survivor_row_ids=["old1", "old2"])

def test_conditional_format_colors_and_dashboard_semantics(tmp_path: Path):
    out=tmp_path/'cf.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    dash = wb[STATS1_SHEET]
    trade_log = wb["Trade Log"]
    # Dashboard semantic metrics use direct full-cell fills rather than text-only formatting.
    assert _cell_fill_rgb(dash["B3"]) == "C6EFCE"
    assert _cell_fill_rgb(dash["B4"]) == "FFC7CE"
    labels = {str(dash.cell(row, 1).value or "").strip(): row for row in range(1, dash.max_row + 1)}
    assert "Expectancy %" not in labels
    assert _cell_fill_rgb(dash.cell(labels["Min win %"], 2)) == "C6EFCE"
    assert _cell_fill_rgb(dash.cell(labels["Max loss %"], 2)) == "FFC7CE"
    assert dash.max_column == 4
    for row in range(13, 17):
        for col in (8, 9):
            assert dash.cell(row, col).value in (None, "")
            assert _cell_fill_rgb(dash.cell(row, col)) == ""

    # Trade Log row-level rules cover the full visible row without overlapping value-cell fill rules.
    tr = _cf_ranges(trade_log)
    assert any(r.startswith(f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}") for r in tr)
    assert not any("M2:M" in r for r in tr)
    assert not any("N2:P" in r for r in tr)
    colors = _all_rule_colors(trade_log) + _all_rule_colors(dash) + _all_rule_colors(wb["P&L Calendar"]) + _all_rule_colors(wb[SYMBOLS_SHEET])
    assert any("C6EFCE" in f and "006100" in c for f, c in colors)
    assert any("FFC7CE" in f and "9C0006" in c for f, c in colors)

def test_read_source_cashflow_new_balance_falls_back_to_balance_after_zero(tmp_path: Path):
    snap = sample_snapshot()
    snap["items"] = [
        {'id':'t1','row_type':'trade','account':'BINANCE','symbol':'BTCUSDT','side':'BUY','open_time':'2026-01-01','close_time':'2026-01-01','net_profit':1.0,'balance_after_trade':396.65720524,'currency':'USDT'},
        {'id':'c1','row_type':'cashflow','account':'BINANCE','symbol':'CASHFLOW','side':'WITHDRAWAL','open_time':'2026-01-02','close_time':'2026-01-02','net_profit':-396.65720524,'balance_after_trade':0,'cashflow_amount':-396.65720524,'cashflow_new_balance':'','currency':'USDT'},
    ]
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    headers = {str(ws.cell(1, c).value): c for c in range(1, ws.max_column + 1)}
    ws.cell(_trade_data_row(), headers["Cashflow New Balance"]).value = None
    wb.save(out)
    wb.close()

    parsed = read_master_journal_source(out)
    cashflow_row = next(i for i in parsed["items"] if i.get("row_type") == "cashflow")
    assert cashflow_row["cashflow_new_balance"] == 0
    assert cashflow_row["cashflow_new_balance"] is not None
    assert parsed["cashflow_ledger"]["BINANCE"][-1]["new_balance"] == 0


def test_build_workbook_forces_blank_setup_for_semantic_rows(tmp_path: Path):
    snap = {
        "items": [
            {"id":"m1","row_type":"monthly_aud_reval","account":"BYBIT","symbol":"MONTHLY AUD P/L","side":"","open_time":"2026-01-31","close_time":"2026-01-31","result_cash":1.0,"notes":"monthly","setup":"STALE"},
            {"id":"c1","row_type":"cashflow","account":"BYBIT","symbol":"CASHFLOW","side":"DEPOSIT","open_time":"2026-01-20","close_time":"2026-01-20","cashflow_amount":10.0,"cashflow_new_balance":100.0,"notes":"cash detail","setup":"STALE"},
        ],
        "stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},
        "balances":[],
    }
    out = tmp_path / "semantic_blank_setup.xlsx"
    build_master_journal_workbook(snap, out)
    ws = load_workbook(out)["Trade Log"]
    setup_col = _header_col(ws, 'Setup')
    notes_col = _header_col(ws, 'Notes')
    assert ws.cell(4, setup_col).value in ("", None) and ws.cell(4, notes_col).value == "monthly"
    assert ws.cell(5, setup_col).value in ("", None) and ws.cell(5, notes_col).value == "cash detail"

def test_instrument_currency_and_percent_formats(tmp_path: Path):
    out=tmp_path/'fmt.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    inst = wb[SYMBOLS_SHEET]
    headers = _instrument_averages_header_map(inst)
    row = INSTRUMENT_AVERAGES_DATA_START_ROW
    for header in (
        "Net P/L %", "Avg P/L %", "Win Rate %",
        "Avg stop %", "Avg stop % (W)", "Avg stop % (L)",
        "Avg target %", "Avg target % (W)", "Avg target % (L)",
    ):
        assert inst.cell(row, headers[header]).number_format == "0.00%"
    assert inst.cell(row, headers["Net R Multiple"]).number_format == '0.000"R"'
    assert inst.cell(row, headers["Win Rate %"]).value == 1.0
    assert inst.cell(row, headers["Net P/L %"]).number_format == "0.00%"
    assert inst.cell(row, headers["Wins"]).number_format == "0;-0;;@"
    assert inst.cell(row, headers["Losses"]).number_format == "0;-0;;@"
    for header in ("Net R Multiple", "Net P/L %", "Avg P/L %"):
        assert _cell_fill_rgb(inst.cell(row, headers[header])) == PROFIT_FILL

def test_dashboard_layout_style_columns(tmp_path: Path):
    out=tmp_path/'db.xlsx'; build_master_journal_workbook(sample_snapshot(), out); wb=load_workbook(out)
    dash=wb[STATS1_SHEET]
    assert dash['A1'].fill.fgColor.type != 'rgb' or dash['A1'].fill.fgColor.rgb != '000B1220'
    assert dash['I2'].value != 'Instrument leaders'
    expected_duration_labels = [
        "Min duration", "Avg duration",
        "Avg winning trade duration", "Avg losing trade duration",
        "Max duration",
        "Min Move to Break Even", "Average Move to Break Even", "Max Move to Break Even",
        "Min Move to Profit", "Average Move to Profit", "Max Move to Profit",
    ]
    labels = defaultdict(list)
    for row in range(1, dash.max_row + 1):
        label = str(dash.cell(row, 1).value or "").strip()
        if label:
            labels[label].append(row)
    duration_start = next(row for row in labels["Min duration"] if row < labels["Winners"][0])
    duration_rows = range(duration_start, duration_start + len(expected_duration_labels))
    assert [dash.cell(row, 1).value for row in duration_rows] == expected_duration_labels
    assert all(str(dash.cell(row, 1).value or "").strip() != "Source" for row in range(1, dash.max_row + 1))

    for section, expected_seconds in (("Winners", 3700), ("Losers", 7215)):
        section_row = labels[section][0]
        next_section_row = labels["Losers"][0] if section == "Winners" else labels["Side"][0]
        section_labels = {
            str(dash.cell(row, 1).value or "").strip(): row
            for row in range(section_row + 1, next_section_row)
            if str(dash.cell(row, 1).value or "").strip()
        }
        assert [dash.cell(section_labels[label], 1).value for label in ("Min duration", "Avg duration", "Max duration")] == [
            "Min duration", "Avg duration", "Max duration",
        ]
        for label in ("Min duration", "Avg duration", "Max duration"):
            row = section_labels[label]
            assert _parse_duration_text(dash.cell(row, 2).value) == expected_seconds
            assert dash.cell(row, 1).font.bold is True
            assert dash.cell(row, 1).font.italic is False
            assert dash.cell(row, 1).alignment.horizontal == "left"
        section_cell = dash.cell(section_row, 1)
        assert section_cell.font.bold is True
        assert section_cell.alignment.horizontal == "left"

def test_read_master_journal_source_parses_core_fields(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    parsed = read_master_journal_source(out)
    trades = [r for r in parsed["items"] if r.get("row_type") == "trade"]
    assert trades
    row = trades[0]
    for key in ("id", "qty", "entry_price", "exit_price", "stop_loss", "take_profit", "net_profit", "result_pct", "r_multiple", "trade_duration_seconds", "is_test_trade"):
        assert key in row


def test_read_source_repairs_stale_excel_id_and_dedupes_execution(tmp_path: Path):
    snapshot = {
        "items": [{
            "id": "oanda_export:live:367:370",
            "trade_number": "F1010",
            "row_type": "trade",
            "account": "OANDA LIVE",
            "asset_class": "fx",
            "symbol": "AUDJPY",
            "side": "BUY",
            "open_time": "2024-03-22 12:05:11",
            "close_time": "2024-03-22 12:23:45",
            "qty": 0.06663,
            "entry_price": 99.334,
            "exit_price": 99.185,
            "stop_loss": 99.187,
            "take_profit": 99.628,
            "net_profit": -10.0586,
            "notes": "canonical",
        }],
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
    }
    path = tmp_path / "stale_duplicate.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    headers = _trade_log_header_map(ws)
    source_row = TRADE_LOG_DATA_START_ROW
    duplicate_row = source_row + 1
    for col in range(1, ws.max_column + 1):
        ws.cell(duplicate_row, col).value = ws.cell(source_row, col).value
    ws.cell(duplicate_row, headers["Row ID"]).value = (
        "excel:PEPPERSTONE DEMO:Sheet0:541:AUDCAD:2018-07-04T11:34:00"
    )
    ws.cell(duplicate_row, headers["Entry Price"]).value = 99.33
    ws.cell(duplicate_row, headers["Exit Price"]).value = 99.19
    ws.cell(duplicate_row, headers["Notes"]).value = "duplicate"
    wb.save(path)
    wb.close()

    parsed = read_master_journal_source(path)
    trades = [row for row in parsed["items"] if row.get("row_type") == "trade"]
    assert len(trades) == 1
    assert trades[0]["id"] == "oanda_export:live:367:370"
    assert trades[0]["notes"] == "canonical"
    assert parsed["diagnostics"]["duplicate_execution_rows_removed"] == 1
    repairs = parsed["diagnostics"]["repaired_corrupted_row_ids"]
    assert len(repairs) == 1
    assert repairs[0]["reason"] == "stale_excel_row_id"
    assert repairs[0]["mismatched_fields"] == ["account", "symbol", "date"]

    update = update_master_journal_workbook_data_only(
        path,
        {"items": parsed["items"], "stats": {"totals": {}, "groups": {}}, "balances": []},
    )
    candidate = Path(update["candidate_path"])
    updated = load_workbook(candidate)
    updated_trade_log = updated["Trade Log"]
    _, _, _, filter_max_row = range_boundaries(updated_trade_log.auto_filter.ref)
    assert filter_max_row == TRADE_LOG_DATA_START_ROW
    assert all(
        updated_trade_log.cell(TRADE_LOG_DATA_START_ROW + 1, col).value in (None, "")
        for col in range(1, updated_trade_log.max_column + 1)
    )
    updated.close()


def test_read_master_journal_source_parses_result_percent_alias(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / "result_pct_alias.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Open Time", "Close Time", "Account", "Symbol", "Side", "Result %"])
    ws.append(["2026-01-01 00:00:00", "2026-01-01 01:00:00", "OANDA DEMO", "EURUSD", "BUY", 0.0125])
    wb.save(p)
    out = read_master_journal_source(p)
    trade = next(r for r in out["items"] if r.get("row_type") == "trade")
    assert trade["result_pct"] == pytest.approx(1.25)


def test_read_master_journal_source_parses_numeric_ddhhmmss_duration_as_seconds(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / "duration_numeric.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Open Time", "Close Time", "Account", "Symbol", "Side", "Trade Duration (DD:HH:MM:SS)", "Row ID"])
    ws.append(["2026-01-01 00:00:00", "2026-01-01 00:00:41", "A", "EURUSD", "BUY", 41, "r1"])
    ws.append(["2026-01-01 00:00:00", "2026-01-01 00:05:03", "A", "EURUSD", "BUY", 503, "r2"])
    ws.append(["2026-01-01 00:00:00", "2026-01-01 01:01:01", "A", "EURUSD", "BUY", 10101, "r3"])
    wb.save(p)
    out = read_master_journal_source(p)
    rows = {r["id"]: r for r in out["items"]}
    assert rows["r1"]["trade_duration_seconds"] == 41
    assert rows["r2"]["trade_duration_seconds"] == 303
    assert rows["r3"]["trade_duration_seconds"] == 3661


def test_read_master_journal_source_derives_duration_when_cell_blank(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / "duration_derived.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Open Time", "Close Time", "Account", "Symbol", "Side", "Trade Duration (DD:HH:MM:SS)", "Row ID"])
    ws.append(["2026-01-01 00:00:00", "2026-01-01 00:01:07", "A", "EURUSD", "BUY", "", "r1"])
    wb.save(p)
    out = read_master_journal_source(p)
    row = next(r for r in out["items"] if r["id"] == "r1")
    assert row["trade_duration_seconds"] == 67


def test_instrument_averages_op_and_duration_not_blank_after_data_only_update(tmp_path: Path):
    p = tmp_path / "master.xlsx"
    snap = sample_snapshot()
    if snap.get("stats") and snap["stats"].get("by_instrument"):
        for rec in snap["stats"]["by_instrument"]:
            if isinstance(rec, dict):
                rec["net_result_pct"] = rec.get("net_result_pct", 2.5)
                rec["avg_result_pct"] = rec.get("avg_result_pct", 1.25)
                rec["min_trade_duration_seconds"] = rec.get("min_trade_duration_seconds", 41)
                rec["avg_trade_duration_seconds"] = rec.get("avg_trade_duration_seconds", 303)
                rec["max_trade_duration_seconds"] = rec.get("max_trade_duration_seconds", 3661)
    build_master_journal_workbook(snap, p)
    wb = load_workbook(p)
    inst = wb[SYMBOLS_SHEET]
    legacy_headers = _instrument_averages_header_map(inst)
    for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, inst.max_row + 1):
        if inst.cell(row, legacy_headers["Symbol"]).value in (None, ""):
            continue
        for header, value in (
            ("Shortest duration (DD:HH:MM:SS)", 41),
            ("Avg duration (DD:HH:MM:SS)", 303),
            ("Longest duration (DD:HH:MM:SS)", 3661),
        ):
            cell = inst.cell(row, legacy_headers[header])
            cell.value = value
            cell.number_format = r"00\:00\:00\:00"
    # Mimic the live alias header style while preserving whichever canonical
    # header row/alignment the source workbook already uses.
    duration_header_alignment_by_name = {}
    for canonical, alias in (
        ("Shortest duration (DD:HH:MM:SS)", "Shortest (DD:HH:MM:SS)"),
        ("Longest duration (DD:HH:MM:SS)", "Longest (DD:HH:MM:SS)"),
    ):
        column = legacy_headers[canonical]
        header_row = next(
            row
            for row in (INSTRUMENT_AVERAGES_GROUP_HEADER_ROW, INSTRUMENT_AVERAGES_FILTER_HEADER_ROW)
            if inst.cell(row, column).value == canonical
        )
        duration_header_alignment_by_name[canonical] = copy(inst.cell(header_row, column).alignment)
        inst.cell(header_row, column).value = alias
    _ensure_trade_log_headers(wb)
    for row in range(TRADE_LOG_DATA_START_ROW, TRADE_LOG_DATA_START_ROW + 2):
        wb["Trade Log"].row_dimensions[row].height = 15
    wb.save(p); wb.close()
    res = update_master_journal_workbook_data_only(p, snap)
    Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)
    inst2 = out[SYMBOLS_SHEET]
    h2 = _instrument_averages_header_map(inst2)
    net_col = h2["Net P/L %"]
    avg_col = h2["Avg P/L %"]
    s_col = h2["Shortest duration (DD:HH:MM:SS)"]
    a_col = h2["Avg duration (DD:HH:MM:SS)"]
    l_col = h2["Longest duration (DD:HH:MM:SS)"]
    vals = [
        (
            inst2.cell(r, net_col).value,
            inst2.cell(r, avg_col).value,
            inst2.cell(r, s_col).value,
            inst2.cell(r, a_col).value,
            inst2.cell(r, l_col).value,
        )
        for r in range(INSTRUMENT_AVERAGES_DATA_START_ROW, inst2.max_row + 1)
    ]
    assert any(isinstance(v[0], (int, float)) or isinstance(v[1], (int, float)) for v in vals)
    assert any(all(isinstance(x, str) and _parse_duration_text(x) is not None for x in v[2:]) for v in vals)
    for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, inst2.max_row + 1):
        if inst2.cell(row, h2["Symbol"]).value in (None, ""):
            continue
        for col in (s_col, a_col, l_col):
            assert inst2.cell(row, col).number_format == "General"
        assert _parse_duration_text(inst2.cell(row, col).value) is not None
    for canonical, col in (
        ("Shortest duration (DD:HH:MM:SS)", s_col),
        ("Longest duration (DD:HH:MM:SS)", l_col),
    ):
        header_cell = inst2.cell(INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, col)
        if header_cell.value in (None, "") and inst2.cell(INSTRUMENT_AVERAGES_GROUP_HEADER_ROW, col).value not in (None, ""):
            header_cell = inst2.cell(INSTRUMENT_AVERAGES_GROUP_HEADER_ROW, col)
        assert header_cell.alignment == duration_header_alignment_by_name[canonical]
    assert inst2.auto_filter.ref
    out.close()


def test_monthly_aud_row_uses_result_currency_and_excluded_from_metrics(tmp_path: Path):
    s = sample_snapshot()
    s["items"] = [
        {
            "id": "t1",
            "row_type": "trade",
            "symbol": "EURUSD",
            "account": "OANDA",
            "open_time": "2026-04-02T00:00:00+10:00",
            "close_time": "2026-04-02T01:00:00+10:00",
            "net_profit": 10,
            "result_pct": 1.0,
        },
        {
            "id": "monthly_aud_reval:bybit_live:2026-04",
            "row_type": "monthly_aud_reval",
            "account": "live",
            "account_label": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "open_time": "2026-04-01T00:00:00+10:00",
            "close_time": "2026-04-30T23:59:59+10:00",
            "result_cash": 123.45,
            "result_currency": "AUD",
        },
    ]
    out = tmp_path / "monthly.xlsx"
    build_master_journal_workbook(s, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    symbol_col = _header_col(ws, "Symbol")
    monthly_rows = [r for r in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1) if ws.cell(r, symbol_col).value == "MONTHLY AUD P/L"]
    assert len(monthly_rows) == 1
    mr = monthly_rows[0]
    assert ws.cell(mr, _header_col(ws, "Net P/L")).value == 123.45
    fmt = str(ws.cell(mr, _header_col(ws, "Net P/L")).number_format or "")
    assert "AUD" in fmt
    assert "UNKNOWN" not in fmt
    # metrics remain from trade rows only
    cal = wb["P&L Calendar"]
    assert _calendar_month_cell(cal, 2026, "April").value == "1.00%, R N/A, 1 trade"


def test_read_master_journal_source_monthly_aud_roundtrip_fields(tmp_path: Path):
    snapshot = {
        "items": [{
            "id": "monthly_aud_reval:bybit_live:2026-04",
            "row_type": "monthly_aud_reval",
            "account": "Bybit Live",
            "account_label": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "open_time": "2026-04-01T00:00:00+10:00",
            "close_time": "2026-04-30T23:59:59+10:00",
            "result_cash": 123.45,
            "result_currency": "AUD",
        }],
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
    }
    out = tmp_path / "monthly_roundtrip.xlsx"
    build_master_journal_workbook(snapshot, out)
    parsed = read_master_journal_source(out)
    monthly = next(r for r in parsed["items"] if r.get("row_type") == "monthly_aud_reval")
    assert monthly["result_cash"] == pytest.approx(123.45)
    assert monthly["result_currency"] == "AUD"
    assert (monthly.get("raw_refs") or {}).get("period_month") == "2026-04"
    assert monthly.get("net_profit") in (None, "")
    assert monthly.get("realized_pnl") in (None, "")


def test_preservation_refresh_keeps_o6_monthly_value_aud_and_crypto_usdt(
    tmp_path: Path,
):
    monthly_id = "monthly_aud_reval:bybit_live:2026-06"
    snapshot = {
        "items": [
            {
                "id": "crypto-usdt-row",
                "row_type": "trade",
                "account": "BYBIT",
                "asset_class": "crypto",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "open_time": "2026-06-01T00:00:00Z",
                "close_time": "2026-06-01T01:00:00Z",
                "entry_price": 100.0,
                "exit_price": 101.0,
                "net_profit": 5.5,
                "currency": "USDT",
                "result_currency": "USDT",
            },
            {
                "id": "fx-aud-row",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "asset_class": "fx",
                "symbol": "EURUSD",
                "side": "BUY",
                "open_time": "2026-06-02T00:00:00Z",
                "close_time": "2026-06-02T01:00:00Z",
                "entry_price": 1.1,
                "exit_price": 1.11,
                "net_profit": 2.0,
                "currency": "AUD",
                "result_currency": "AUD",
            },
            {
                "id": monthly_id,
                "row_type": "monthly_aud_reval",
                "account": "BYBIT",
                "account_label": "BYBIT",
                "symbol": "MONTHLY AUD P/L",
                "open_time": "2026-06-01T00:00:00Z",
                "close_time": "2026-06-30T23:59:59Z",
                "result_cash": 12.95,
                "result_currency": "AUD",
                "currency": "AUD",
            },
        ],
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
    }
    path = tmp_path / "o6-aud-preservation.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    trade_log = wb["Trade Log"]
    net_col = _header_col(trade_log, "Net P/L")
    currency_col = _header_col(trade_log, "Currency")
    monthly_row = _trade_log_row_by_id(trade_log, monthly_id)
    crypto_row = _trade_log_row_by_id(trade_log, "crypto-usdt-row")
    assert monthly_row == 6
    assert net_col == 15
    assert trade_log["O6"].value == pytest.approx(12.95)
    trade_log.cell(monthly_row, net_col).number_format = '#,##0.######## "USDT"'
    trade_log.cell(crypto_row, net_col).number_format = '#,##0.00 "AUD"'
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
    )
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)

    wb = load_workbook(path)
    try:
        trade_log = wb["Trade Log"]
        monthly_row = _trade_log_row_by_id(trade_log, monthly_id)
        crypto_row = _trade_log_row_by_id(trade_log, "crypto-usdt-row")
        monthly_cell = trade_log.cell(monthly_row, net_col)
        crypto_cell = trade_log.cell(crypto_row, net_col)
        assert monthly_row == 6 and monthly_cell.value == pytest.approx(12.95)
        assert trade_log.cell(monthly_row, currency_col).value == "AUD"
        assert "AUD" in monthly_cell.number_format and "USDT" not in monthly_cell.number_format
        assert trade_log.cell(crypto_row, currency_col).value == "USDT"
        assert "USDT" in crypto_cell.number_format and "AUD" not in crypto_cell.number_format
    finally:
        wb.close()


def test_workbook_source_dedupes_canonical_monthly_row_id_and_keeps_best_record(tmp_path: Path):
    monthly_id = "monthly_aud_reval:bybit_live:2026-04"
    snapshot = {
        "items": [
            {
                "id": "ordinary-shared-id",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "symbol": "EURUSD",
                "side": "BUY",
                "open_time": "2026-04-01T00:00:00Z",
                "close_time": "2026-04-01T01:00:00Z",
                "qty": 1,
                "entry_price": 1.1,
                "exit_price": 1.2,
                "net_profit": 10.0,
            },
            {
                "id": "ordinary-shared-id",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "symbol": "GBPUSD",
                "side": "SELL",
                "open_time": "2026-04-02T00:00:00Z",
                "close_time": "2026-04-02T01:00:00Z",
                "qty": 2,
                "entry_price": 1.3,
                "exit_price": 1.2,
                "net_profit": 20.0,
            },
            {
                "id": monthly_id,
                "row_type": "monthly_aud_reval",
                "account": "Bybit Live",
                "account_label": "Bybit Live",
                "symbol": "MONTHLY AUD P/L",
                "open_time": "2026-04-01T00:00:00Z",
                "close_time": "2026-04-30T23:59:59Z",
                "result_cash": 123.45,
                "result_currency": "AUD",
                "notes": "complete monthly record",
            },
        ],
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
    }
    path = tmp_path / "monthly_duplicate_source.xlsx"
    build_master_journal_workbook(snapshot, path)

    wb = load_workbook(path)
    ws = wb["Trade Log"]
    monthly_row = _trade_log_row_by_id(ws, monthly_id)
    complete_values = [ws.cell(monthly_row, col).value for col in range(1, len(TRADE_LOG_HEADERS) + 1)]
    ws.cell(monthly_row, _header_col(ws, "Net P/L")).value = None
    ws.cell(monthly_row, _header_col(ws, "Currency")).value = ""
    ws.cell(monthly_row, _header_col(ws, "Notes")).value = ""
    ws.append(complete_values)
    wb.save(path)
    wb.close()

    parsed = read_master_journal_source(path)
    monthly_rows = [row for row in parsed["items"] if row.get("id") == monthly_id]
    assert len(monthly_rows) == 1
    assert monthly_rows[0]["result_cash"] == pytest.approx(123.45)
    assert monthly_rows[0]["notes"] == "complete monthly record"
    assert [row.get("id") for row in parsed["items"]].count("ordinary-shared-id") == 2
    assert parsed["diagnostics"]["duplicate_monthly_aud_reval_rows_removed"] == 1
    assert parsed["diagnostics"]["deduplicated_monthly_aud_reval_row_ids"] == [monthly_id]

    result = update_master_journal_workbook_data_only(
        path,
        parsed,
        preserve_existing_layout=True,
    )
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    repaired_wb = load_workbook(path)
    try:
        repaired = repaired_wb["Trade Log"]
        row_id_col = _header_col(repaired, "Row ID")
        repaired_ids = [
            str(repaired.cell(row, row_id_col).value or "")
            for row in range(TRADE_LOG_DATA_START_ROW, repaired.max_row + 1)
        ]
        assert repaired_ids.count(monthly_id) == 1
        assert repaired_ids.count("ordinary-shared-id") == 2
    finally:
        repaired_wb.close()


def test_monthly_dedupe_groups_reserved_id_even_when_one_candidate_is_malformed():
    monthly_id = "monthly_aud_reval:bybit_live:2026-04"
    rows = [
        {
            "id": monthly_id,
            "row_type": "trade",
            "symbol": "EURUSD",
            "net_profit": 999.0,
        },
        {
            "id": monthly_id,
            "row_type": "monthly_aud_reval",
            "account": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "close_time": "2026-04-30T23:59:59Z",
            "result_cash": 123.45,
            "result_currency": "AUD",
        },
        {"id": "ordinary-shared-id", "row_type": "trade", "symbol": "EURUSD"},
        {"id": "ordinary-shared-id", "row_type": "trade", "symbol": "GBPUSD"},
    ]

    deduped, diagnostics = _dedupe_monthly_aud_reval_rows(rows)

    monthly_rows = [row for row in deduped if row.get("id") == monthly_id]
    assert len(monthly_rows) == 1
    assert monthly_rows[0]["row_type"] == "monthly_aud_reval"
    assert monthly_rows[0]["result_cash"] == pytest.approx(123.45)
    assert [row.get("id") for row in deduped].count("ordinary-shared-id") == 2
    assert diagnostics["duplicate_monthly_aud_reval_rows_removed"] == 1


def test_trade_log_commission_zero_none_blank_and_nonzero(tmp_path: Path):
    s = sample_snapshot()
    s["items"] = [
        {"id":"c0","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-01","close_time":"2026-01-01","commission":0.0,"net_profit":1.0,"result_pct":1.0,"commission_currency":"AUD"},
        {"id":"c1","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-02","close_time":"2026-01-02","commission":None,"net_profit":1.0,"result_pct":1.0,"commission_currency":"AUD"},
        {"id":"c2","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-03","close_time":"2026-01-03","commission":"","net_profit":1.0,"result_pct":1.0,"commission_currency":"AUD"},
        {"id":"c3","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-04","close_time":"2026-01-04","commission":1.25,"net_profit":1.0,"result_pct":1.0,"commission_currency":"AUD"},
    ]
    out = tmp_path / "commission.xlsx"
    build_master_journal_workbook(s, out)
    ws = load_workbook(out)["Trade Log"]
    comm_col = _header_col(ws, 'Commission')
    assert ws.cell(4, comm_col).value in ("", None)
    assert ws.cell(5, comm_col).value in ("", None)
    assert ws.cell(6, comm_col).value in ("", None)
    assert ws.cell(7, comm_col).value == 1.25
    assert "AUD" in str(ws.cell(7, comm_col).number_format or "")


def test_trade_log_never_uses_oanda_spread_metrics_as_commission(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"] = [{
        "id": "oanda_export:demo:618:622",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "OANDA DEMO",
        "symbol": "EURUSD",
        "side": "BUY",
        "open_time": "2026-04-30T19:45:59+10:00",
        "close_time": "2026-04-30T19:46:41+10:00",
        "qty": 0.06546,
        "entry_price": 1.16929,
        "exit_price": 1.16910,
        "commission": None,
        "net_profit": -1.7591,
        "balance_after_trade": 1500.65,
        "metrics": {
            "oanda_open_spread_cost": 0.3667,
            "oanda_close_spread_cost": 0.4125,
            "oanda_total_spread_cost": 0.7792,
        },
    }]
    out = tmp_path / "oanda_repaired.xlsx"
    build_master_journal_workbook(snapshot, out)
    ws = load_workbook(out)["Trade Log"]
    row_id_col = _header_col(ws, "Row ID")
    row_number = next(
        row
        for row in range(2, ws.max_row + 1)
        if ws.cell(row, row_id_col).value == "oanda_export:demo:618:622"
    )
    assert ws.cell(row_number, _header_col(ws, "Commission")).value in ("", None)


def test_trade_log_oanda_live_zero_commission_blank_and_spread_metrics_ignored(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"] = [{
        "id": "oanda_export:live:460:464",
        "row_type": "trade",
        "source": "oanda_transaction_export",
        "account": "OANDA LIVE",
        "symbol": "EURUSD",
        "side": "BUY",
        "open_time": "2025-11-06T07:16:35+10:00",
        "close_time": "2025-11-06T11:28:13+10:00",
        "qty": 0.06801,
        "entry_price": 1.14910,
        "exit_price": 1.15084,
        "commission": 0.0,
        "swap": 0.9922,
        "net_profit": -17.3026,
        "balance_after_trade": 1479.31,
        "metrics": {
            "oanda_open_spread_cost": 0.5407,
            "oanda_close_spread_cost": 0.5574,
            "oanda_total_spread_cost": 1.0981,
        },
    }]
    out = tmp_path / "oanda_live_repaired.xlsx"
    build_master_journal_workbook(snapshot, out)
    ws = load_workbook(out)["Trade Log"]
    row_id_col = _header_col(ws, "Row ID")
    row_number = next(
        row
        for row in range(2, ws.max_row + 1)
        if ws.cell(row, row_id_col).value == "oanda_export:live:460:464"
    )
    assert ws.cell(row_number, _header_col(ws, "Commission")).value in ("", None)


def test_trade_log_currency_inference_avoids_unknown_and_respects_fx_vs_crypto(tmp_path: Path):
    s = sample_snapshot()
    s["items"] = [
        {"id":"o1","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-01","close_time":"2026-01-01","commission":None,"net_profit":1.0,"result_pct":1.0},
        {"id":"p1","row_type":"trade","account":"PEPPERSTONE LIVE","symbol":"GBPUSD","side":"BUY","open_time":"2026-01-02","close_time":"2026-01-02","net_profit":2.0,"result_pct":2.0},
        {"id":"m1","row_type":"monthly_aud_reval","account":"Bybit Live","symbol":"MONTHLY AUD P/L","side":"","open_time":"2026-01-31","close_time":"2026-01-31","result_cash":3.0,"net_profit":3.0},
        {"id":"b1","row_type":"trade","account":"BYBIT","symbol":"BTCUSDT","side":"SELL","open_time":"2026-01-03","close_time":"2026-01-03","net_profit":4.0,"result_pct":4.0},
        {"id":"f1","row_type":"trade","account":"OANDA DEMO","symbol":"USDCAD","side":"BUY","open_time":"2026-01-04","close_time":"2026-01-04","net_profit":5.0,"result_pct":5.0},
        {"id":"f2","row_type":"trade","account":"OANDA DEMO","symbol":"USDCHF","side":"BUY","open_time":"2026-01-05","close_time":"2026-01-05","net_profit":6.0,"result_pct":6.0},
    ]
    out = tmp_path / "currency_infer.xlsx"
    build_master_journal_workbook(s, out)
    ws = load_workbook(out)["Trade Log"]
    headers = [str(c.value or "") for c in ws[1]]
    row_id_col = headers.index("Row ID") + 1
    row_map = {str(ws.cell(r, row_id_col).value): r for r in range(2, ws.max_row + 1)}
    for rid in ("o1","p1","m1","b1","f1","f2"):
        assert rid in row_map
        assert "UNKNOWN" not in str(ws.cell(row_map[rid], _header_col(ws, 'Commission')).number_format or "")
        assert "UNKNOWN" not in str(ws.cell(row_map[rid], _header_col(ws, 'Net P/L')).number_format or "")
    assert "AUD" in str(ws.cell(row_map["o1"], _header_col(ws, 'Net P/L')).number_format or "")
    assert "AUD" in str(ws.cell(row_map["p1"], _header_col(ws, 'Net P/L')).number_format or "")
    assert "AUD" in str(ws.cell(row_map["m1"], _header_col(ws, 'Net P/L')).number_format or "")
    assert "USDT" in str(ws.cell(row_map["b1"], _header_col(ws, 'Net P/L')).number_format or "")
    assert "AUD" in str(ws.cell(row_map["f1"], _header_col(ws, 'Net P/L')).number_format or "")
    assert "AUD" in str(ws.cell(row_map["f2"], _header_col(ws, 'Net P/L')).number_format or "")
    assert ws.cell(row_map["o1"], _header_col(ws, "Commission")).value in ("", None)

def test_update_data_only_repairs_unknown_trade_log_currency_formats(tmp_path: Path):
    s = sample_snapshot()
    s["items"] = [
        {"id":"o1","row_type":"trade","account":"OANDA DEMO","symbol":"EURUSD","side":"BUY","open_time":"2026-01-01","close_time":"2026-01-01","net_profit":1.0,"result_pct":1.0},
        {"id":"b1","row_type":"trade","account":"BYBIT","symbol":"BTCUSDT","side":"SELL","open_time":"2026-01-02","close_time":"2026-01-02","net_profit":2.0,"result_pct":2.0},
        {"id":"m1","row_type":"monthly_aud_reval","account":"Bybit Live","symbol":"MONTHLY AUD P/L","open_time":"2026-01-31","close_time":"2026-01-31","result_cash":3.0,"net_profit":3.0},
    ]
    out = tmp_path / "repair_unknown.xlsx"
    build_master_journal_workbook(s, out)
    wb = load_workbook(out); ws = wb["Trade Log"]
    ws.cell(_trade_data_row(), _header_col(ws, "Commission")).number_format = '#,##0.00 "UNKNOWN"'
    ws.cell(_trade_data_row(), _header_col(ws, "Net P/L")).number_format = '#,##0.00 "UNKNOWN"'
    ws.cell(5, _header_col(ws, "Net P/L")).number_format = '#,##0.00 "UNKNOWN"'
    ws.cell(4, _header_col(ws, "Net P/L")).number_format = '#,##0.00 "UNKNOWN"'
    wb.save(out); wb.close()
    res = update_master_journal_workbook_data_only(out, s)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(out)
    ws2 = load_workbook(out)["Trade Log"]
    assert ws2.cell(1, _header_col(ws2, "Target Price")).value == "Target Price"
    assert ws2.cell(1, _header_col(ws2, "Target Distance")).value == "Target Distance"
    assert ws2.cell(1, _header_col(ws2, "Commission")).value == "Commission"
    assert ws2.cell(1, _header_col(ws2, "Net P/L")).value == "Net P/L"
    commission_col = _header_col(ws2, "Commission")
    net_pl_col = _header_col(ws2, "Net P/L")
    for r in range(2, ws2.max_row + 1):
        assert "UNKNOWN" not in str(ws2.cell(r, commission_col).number_format or "")
        assert "UNKNOWN" not in str(ws2.cell(r, net_pl_col).number_format or "")
        assert "UNKNOWN" not in str(ws2.cell(r, _header_col(ws2, "Target Price")).number_format or "")
        assert "UNKNOWN" not in str(ws2.cell(r, _header_col(ws2, "Target Distance")).number_format or "")

def test_metric_refresh_same_row_sections_and_non_a_balance_block(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path/'mj.xlsx'
    wb=Workbook(); ws=wb.active; ws.title='Dashboard'; wb.create_sheet('Trade Log'); wb.create_sheet('Instrument Averages')
    # anchors on same row
    ws['A1']='Overall'; ws['D1']='FX'; ws['G1']='Crypto'; ws['J1']='Winners'; ws['J8']='Losers'; ws['J14']='Drawdown'; ws['M1']='Instrument leaders'
    ws['P1']='Account Balances'
    # labels
    for base in ['A','D','G']:
        ws[f'{base}2']='Trades'; ws[f'{base}3']='Avg R'; ws[f'{base}4']='Win rate'; ws[f'{base}5']='Max loss %'; ws[f'{base}6']='Source'
    ws['P2']='Account'; ws['Q2']='Balance'; ws['R2']='Currency'; ws['S2']='As Of'; ws['P3']='BYBIT'
    ws['B4'].number_format='0.00%'; ws['E4'].number_format='0.00%'; ws['H4'].number_format='0.00%'
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={'stats':{'totals':{},'groups':{'by_market':{'overall':{'trades':1,'avg_r_multiple':2.0,'win_rate_pct':50.0,'min_result_pct':-1.25,'metric_sources':{'min_result_pct':{'symbol':'EURUSD','date':'2026-01-01'}}},'fx':{'trades':2,'avg_r_multiple':3.0,'win_rate_pct':25.0,'min_result_pct':-2.0,'metric_sources':{'min_result_pct':{'symbol':'GBPUSD','date':'2026-01-02'}}},'crypto':{'trades':3,'avg_r_multiple':4.0,'win_rate_pct':75.0,'min_result_pct':-3.0,'metric_sources':{'min_result_pct':{'symbol':'BTCUSDT','date':'2026-01-03'}}}},'risk_expectancy':{},'leaders':{}}},'balances':[{'account_label':'BYBIT','balance':12.5,'currency':'USDT','as_of':'2026-01-04'}]}
    res = update_master_journal_workbook_data_only(p,snap); Path(res["candidate_path"]).replace(p)
    out=load_workbook(p)
    d=out[STATS1_SHEET]
    assert d['B2'].value==1 and d['E2'].value==2 and d['H2'].value==3
    assert d['B3'].value==2.0 and d['E3'].value==3.0 and d['H3'].value==4.0
    assert d['B4'].value==0.5 and d['E4'].value==0.25 and d['H4'].value==0.75
    assert d['Q3'].value == 12.5
    assert d['R3'].value == 'USDT'
    assert 'GBPUSD 2026-01-02' in str(d['E5'].value)
    assert all(str(d.cell(row, 1).value or "").strip() != "Source" for row in range(1, d.max_row + 1))

def test_embedded_fx_crypto_duration_without_duration_section(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p=tmp_path/'d.xlsx'
    wb=Workbook(); ws=wb.active; ws.title='Dashboard'; wb.create_sheet('Trade Log'); wb.create_sheet('Instrument Averages')
    ws['A1']='Overall'; ws['D1']='FX'; ws['G1']='Crypto'; ws['J1']='Winners'; ws['J8']='Losers'; ws['J14']='Drawdown'; ws['M1']='Instrument leaders'; ws['T1']='Account Balances'
    ws['D2']='FX shortest'; ws['D3']='Source'; ws['D4']='FX longest'; ws['D5']='Source'
    ws['G2']='Crypto shortest'; ws['G3']='Source'; ws['G4']='Crypto longest'; ws['G5']='Source'
    ws['T2']='Account'; ws['U2']='Balance'; ws['V2']='Currency'; ws['T3']='Bybit Live'
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={'stats':{'totals':{},'groups':{'by_market':{'overall':{},'fx':{},'crypto':{}},'risk_expectancy':{},'leaders':{},'duration':{'fx_shortest_seconds':10,'fx_longest_seconds':20,'crypto_shortest_seconds':30,'crypto_longest_seconds':40,'metric_sources':{'fx_shortest_seconds':{'symbol':'EURUSD','date':'2026-01-01'},'fx_longest_seconds':{'symbol':'GBPUSD','date':'2026-01-02'},'crypto_shortest_seconds':{'symbol':'BTCUSDT','date':'2026-01-03'},'crypto_longest_seconds':{'symbol':'ETHUSDT','date':'2026-01-04'}}}}},'balances':[{'account_label':'BYBIT','balance':1,'currency':'USDT'}]}
    res = update_master_journal_workbook_data_only(p,snap); Path(res["candidate_path"]).replace(p)
    out=load_workbook(p)[STATS1_SHEET]
    assert out['E2'].value == "10S - EURUSD 2026-01-01" and out['E2'].number_format == "General"
    assert out['E3'].value == "20S - GBPUSD 2026-01-02" and out['E3'].number_format == "General"
    assert out['H2'].value == "30S - BTCUSDT 2026-01-03" and out['H2'].number_format == "General"
    assert out['H3'].value == "40S - ETHUSDT 2026-01-04" and out['H3'].number_format == "General"
    assert all(str(out.cell(row, 1).value or "").strip() != "Source" for row in range(1, out.max_row + 1))

def test_read_master_journal_source_asset_class_regressions(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / 'asset_class.xlsx'
    wb = Workbook(); ws = wb.active; ws.title = 'Trade Log'
    headers = ['Open Time','Close Time','Account','Symbol','Side']
    ws.append(headers)
    ws.append(['2026-01-01','2026-01-01','UNKNOWN','ABCDEF','BUY'])
    ws.append(['2026-01-01','2026-01-01','UNKNOWN','ABC/DEF','BUY'])
    ws.append(['2026-01-01','2026-01-01','PEPPERSTONE LIVE','EURUSD','BUY'])
    ws.append(['2026-01-01','2026-01-01','OANDA LIVE','EUR/USD','BUY'])
    ws.append(['2026-01-01','2026-01-01','BYBIT LIVE','BTCUSD','BUY'])
    ws.append(['2026-01-01','2026-01-01','BINANCE LIVE','ETHUSD','BUY'])
    _ensure_trade_log_headers(wb); wb.save(p)
    parsed = read_master_journal_source(p)
    rows = parsed['items']
    assert rows[0]['asset_class'] == ''
    assert rows[1]['asset_class'] == ''
    assert rows[2]['asset_class'] == 'fx'
    assert rows[3]['asset_class'] == 'fx'
    assert rows[4]['asset_class'] == 'crypto'
    assert rows[5]['asset_class'] == 'crypto'


def test_read_master_journal_source_recomputes_corrupted_monthly_trade_row_id(tmp_path: Path):
    from openpyxl import Workbook

    p = tmp_path / "corrupt_read.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for idx, header in enumerate(TRADE_LOG_HEADERS, start=1):
        ws.cell(1, idx).value = header
    row = {
        "Open Time": "2026-05-02",
        "Close Time": "2026-05-02",
        "Account": "PEPPERSTONE DEMO",
        "Symbol": "EURUSD",
        "Side": "BUY",
        "Qty": 1,
        "Entry Price": 1.1,
        "Exit Price": 1.2,
        "Net P/L": 10,
        "Row Type": "trade",
        "Row ID": "monthly_aud_reval:bybit_live:2026-05",
    }
    for header, value in row.items():
        ws.cell(2, TRADE_LOG_HEADERS.index(header) + 1).value = value
    wb.save(p)

    parsed = read_master_journal_source(p)
    item = parsed["items"][0]
    assert item["row_type"] == "trade"
    assert item["id"].startswith("sig:")
    assert item["id"] != "monthly_aud_reval:bybit_live:2026-05"
    assert parsed["diagnostics"]["repaired_corrupted_row_ids"][0]["reason"] == "invalid_monthly_aud_reval_row_id"


def test_update_master_journal_workbook_data_only_repairs_corrupted_row_id_cells(tmp_path: Path):
    snapshot = sample_snapshot()
    path = tmp_path / "sync_repair.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    row_id_col = _header_col(ws, "Row ID")
    ws.cell(_trade_data_row(), row_id_col).value = "monthly_aud_reval:bybit_live:2026-05"
    wb.save(path)

    result = update_master_journal_workbook_data_only(path, snapshot)
    Path(result["candidate_path"]).replace(path)
    repaired = load_workbook(path)["Trade Log"]
    assert repaired.cell(_trade_data_row(), row_id_col).value == snapshot["items"][0]["id"]
    assert repaired.cell(_trade_data_row(), row_id_col).value != "monthly_aud_reval:bybit_live:2026-05"
    assert result["diagnostics"].get("repaired_trade_log_row_ids", 0) >= 0

def test_instrument_leaders_skips_missing_optional_rows(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p=tmp_path/'leaders.xlsx'
    wb=Workbook(); ws=wb.active; ws.title='Dashboard'; wb.create_sheet('Trade Log'); wb.create_sheet('Instrument Averages')
    ws['A1']='Overall'; ws['D1']='FX'; ws['G1']='Crypto'; ws['J1']='Winners'; ws['J8']='Losers'; ws['J14']='Drawdown'; ws['M1']='Instrument leaders'; ws['T1']='Account Balances'
    ws['M2']='Metric'; ws['N2']='Symbol'; ws['O2']='Wins'; ws['P2']='Losses'; ws['Q2']='Trades'
    ws['M3']='FX most wins'; ws['M4']='FX most losses'; ws['M5']='Crypto most wins'  # missing crypto most losses row intentionally
    ws['T2']='Account'; ws['U2']='Balance'; ws['V2']='Currency'
    ws['T3']='Bybit Live'; ws['U3']='1'; ws['V3']='USDT'
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={'stats':{'totals':{},'groups':{'by_market':{'overall':{},'fx':{},'crypto':{}},'risk_expectancy':{},'duration':{},'leaders':{
        'most_wins_instrument':{'symbol':'EURUSD','wins':4,'losses':1,'trades':5},
        'most_losses_instrument':{'symbol':'GBPUSD','wins':1,'losses':4,'trades':5},
        'fx_most_wins_instrument':{'symbol':'EURUSD','wins':3,'losses':1,'trades':4},
        'fx_most_losses_instrument':{'symbol':'XAUUSD','wins':1,'losses':3,'trades':4},
        'crypto_most_wins_instrument':{'symbol':'BTCUSDT','wins':6,'losses':2,'trades':8},
        'crypto_most_losses_instrument':{'symbol':'ETHUSDT','wins':2,'losses':6,'trades':8},
    }}},'balances':[{'account_label':'BYBIT','balance':2,'currency':'USDT'}]}
    result=update_master_journal_workbook_data_only(p,snap); Path(result["candidate_path"]).replace(p)
    out=load_workbook(p)[STATS1_SHEET]
    assert all(out[cell].value in (None, "") for cell in ("M1", "M2", "M3", "M4", "M5", "N3", "O3", "P3", "Q3"))
    assert result['diagnostics'].get('cleared_stats2_instrument_leaders_table') is True

    result2=update_master_journal_workbook_data_only(p,snap); Path(result2["candidate_path"]).replace(p)
    out2=load_workbook(p)[STATS1_SHEET]
    labels = [str(out2.cell(r, 13).value or '').strip().lower() for r in range(1, out2.max_row + 1)]
    assert labels.count('crypto most losses') == 0
    assert result2['diagnostics'].get('cleared_stats2_instrument_leaders_table') in (None, True)

def test_account_balances_restores_missing_rows_without_layout_mutation(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    src = tmp_path / "m.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    _ensure_trade_log_headers(wb); wb.save(src)
    snap = {'stats':{'totals':{},'groups':{'by_market':{'overall':{},'fx':{},'crypto':{}},'risk_expectancy':{},'leaders':{},'duration':{}}},'balances':[
        {"account_label": "Bybit Demo", "balance": 123.456789, "currency": "USDT", "as_of": "2026-05-16"},
        {"account_label": "BYBIT", "balance": 10.123456789, "currency": "USDT", "as_of": "2026-05-16"},
    ]}
    res = update_master_journal_workbook_data_only(src, snap)
    Path(res["candidate_path"]).replace(src)
    out = load_workbook(src)
    d = out[STATS1_SHEET]
    found = {}
    for r in range(3, d.max_row + 1):
        label = str(d.cell(r, 20).value or "").strip()
        if label in {"BYBIT DEMO", "BYBIT"}:
            found[label] = r
    assert "BYBIT DEMO" in found and "BYBIT" in found
    assert isinstance(d.cell(found["BYBIT DEMO"], 21).value, (int, float))
    assert d.cell(found["BYBIT DEMO"], 22).value == "USDT"
    assert all(
        str(d.cell(2, col).value or "").strip().casefold() != "as of"
        for col in range(1, d.max_column + 1)
    )
    assert _sheetnames_without_target_r_metadata(out) == [
        STATS1_SHEET,
        STATS2_SHEET,
        "Trade Log",
        SYMBOLS_SHEET,
        "P&L Calendar",
        *expected_report_sheet_names(snap),
    ]
    out.close()

def test_account_balances_reuses_blank_row_before_append(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    p = tmp_path / "reuse.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    ws["T3"]="BYBIT"; ws["U3"]=1.0; ws["V3"]="USDT"
    ws["T4"]=None; ws["U4"]=None; ws["V4"]=None
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={'stats':{'totals':{},'groups':{'by_market':{'overall':{},'fx':{},'crypto':{}},'risk_expectancy':{},'leaders':{},'duration':{}}},'balances':[{'account_label':'Bybit Demo','balance':2.5,'currency':'USDT','as_of':'2026-05-16'}]}
    res = update_master_journal_workbook_data_only(p, snap); Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)[STATS1_SHEET]
    assert out["T4"].value == "BYBIT DEMO"
    assert out["U4"].value == 2.5


def test_account_balances_renames_stale_bybit_live_row_to_bybit(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    p = tmp_path / "stale_only.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    ws["T3"]="Bybit Live"; ws["U3"]=1.0; ws["V3"]="USDT"
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[{"account_label":"BYBIT","balance":9.5,"currency":"USDT","as_of":"2026-05-16"}]}
    res = update_master_journal_workbook_data_only(p, snap); Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)[STATS1_SHEET]
    assert out["T3"].value == "BYBIT"
    assert out["U3"].value == 9.5
    assert out["V3"].value == "USDT"
    labels = [str(out.cell(r, 20).value or "").strip() for r in range(3, out.max_row + 1)]
    assert "Bybit Live" not in labels


def test_account_balances_clears_duplicate_stale_bybit_live_row(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    p = tmp_path / "stale_dup.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    ws["T3"]="BYBIT"; ws["U3"]=3.0; ws["V3"]="USDT"
    ws["T4"]="Bybit Live"; ws["U4"]=2.0; ws["V4"]="USDT"
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[{"account_label":"BYBIT","balance":7.0,"currency":"USDT"}]}
    res = update_master_journal_workbook_data_only(p, snap); Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)[STATS1_SHEET]
    assert out["T3"].value == "BYBIT"
    assert out["U3"].value == 7.0
    assert out["T4"].value in (None, "")
    assert out["U4"].value in (None, "")


def test_account_balances_clears_duplicate_stale_bybit_live_alias_row(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    p = tmp_path / "stale_dup_alias.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    ws["T3"]="BYBIT"; ws["U3"]=3.0; ws["V3"]="USDT"
    ws["T4"]="bybit_live"; ws["U4"]=2.0; ws["V4"]="USDT"
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[{"account_label":"BYBIT","balance":7.0,"currency":"USDT"}]}
    res = update_master_journal_workbook_data_only(p, snap); Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)[STATS1_SHEET]
    assert out["T3"].value == "BYBIT"
    assert out["T4"].value in (None, "")

def test_update_data_only_rewrites_calendar_to_one_line_layout(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path / "merged-calendar.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    for merged in list(cal.merged_cells.ranges):
        cal.unmerge_cells(str(merged))
    for row in range(1, cal.max_row + 1):
        for col in range(1, cal.max_column + 1):
            cal.cell(row, col).value = None
    months = ["January","February","March","April","May","June","July","August","September","October","November","December"]
    for i, m in enumerate(months, start=3):
        cal.cell(1, i).value = m
    cal.merge_cells("A2:A3"); cal.merge_cells("A4:A5"); cal.merge_cells("A6:A7")
    cal["A2"]=2026; cal["A4"]=2025; cal["A6"]=2024
    cal["B2"]="P/L %"; cal["B3"]="Total Trades"; cal["B4"]="P/L %"; cal["B5"]="Total Trades"; cal["B6"]="P/L %"; cal["B7"]="Total Trades"
    wb.save(p)
    wb.close()
    snap = {
        "items": [{"id":"t1","row_type":"trade","account":"BYBIT DEMO","symbol":"BTCUSDT","side":"BUY","open_time":"2026-05-01","close_time":"2026-05-01","net_profit":10.0,"result_pct":1.0}],
        "stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},
        "balances":[{"account_label":"BYBIT DEMO","balance":100.0,"currency":"USDT","as_of":"2026-05-16"}],
    }
    res = update_master_journal_workbook_data_only(p, snap)
    Path(res["candidate_path"]).replace(p)
    out = load_workbook(p, data_only=True)
    out_cal = out["P&L Calendar"]
    assert list(out_cal.merged_cells.ranges) == []
    assert out_cal["A1"].value == "Month"
    assert [out_cal.cell(1, col).value for col in range(2, 5)] == [2024, 2025, 2026]
    assert out_cal["A6"].value == "May"
    assert out_cal["D6"].value == "1.00%, R N/A, 1 trade"
    assert out_cal["D2"].value in (None, "")
    assert _cell_fill_rgb(out_cal["D2"]) == ""
    assert out_cal.freeze_panes == "B2"
    assert out_cal.auto_filter.ref == "A1:D13"
    assert not any(str(out_cal.cell(row, 1).value or "").endswith(" Trades") for row in range(2, out_cal.max_row + 1))
    d = out[STATS2_SHEET]
    values = [d.cell(row, col).value for row in range(1, d.max_row + 1) for col in range(1, d.max_column + 1)]
    assert "BYBIT DEMO" in values
    assert any(isinstance(value, (int, float)) and value == 100.0 for value in values)
    out.close()


def test_update_data_only_fails_on_unrepaired_crypto_zero_qty(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path / "zero_qty_fail.xlsx"
    wb=Workbook(); ws=wb.active; ws.title='Dashboard'; wb.create_sheet('Trade Log'); wb.create_sheet('Instrument Averages'); wb.create_sheet('P&L Calendar')
    ws["A1"]="Overall"; ws["D1"]="FX"; ws["G1"]="Crypto"; ws["J1"]="Winners"; ws["J8"]="Losers"; ws["J14"]="Drawdown"; ws["M1"]="Instrument leaders"; ws["T1"]="Account Balances"
    ws["T2"]="Account"; ws["U2"]="Balance"; ws["V2"]="Currency"; ws["W2"]="As Of"
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"items":[{"id":"z1","row_type":"trade","account":"BYBIT","symbol":"BTCUSDT","side":"BUY","qty":0,"entry_price":100,"exit_price":100,"net_profit":0,"open_time":"2026-01-01","close_time":"2026-01-01"}],"stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[]}
    out = update_master_journal_workbook_data_only(p, snap)
    assert out["ok"] is False
    assert "Unrepaired crypto zero-quantity" in str(out.get("error"))


def test_zero_qty_repair_from_raw_refs_closed_size():
    from tools.master_journal_workbook import _repair_or_flag_zero_trade_qty
    row = {"id":"r1","row_type":"trade","account":"BYBIT","symbol":"BTCUSDT","qty":0,"raw_refs":{"closedSize":"0.015"}}
    fixed = _repair_or_flag_zero_trade_qty(dict(row))
    assert fixed["qty"] == 0.015


def test_zero_qty_repair_from_pnl_inference_crypto():
    from tools.master_journal_workbook import _repair_or_flag_zero_trade_qty
    row = {"id":"r2","row_type":"trade","account":"BYBIT","symbol":"BTCUSDT","side":"BUY","qty":0,"entry_price":100.0,"exit_price":110.0,"commission":1.0,"net_profit":9.0}
    fixed = _repair_or_flag_zero_trade_qty(dict(row))
    assert fixed["qty"] == 1.0


def test_zero_qty_fx_is_diagnosed_not_inferred():
    from tools.master_journal_workbook import _repair_or_flag_zero_trade_qty
    row = {"id":"r3","row_type":"trade","account":"OANDA LIVE","symbol":"EUR/USD","side":"BUY","qty":0,"entry_price":1.1,"exit_price":1.2,"commission":0.1,"net_profit":1.0}
    fixed = _repair_or_flag_zero_trade_qty(dict(row))
    assert fixed["qty"] == 0
    assert "zero_qty_unrepaired_fx" in (fixed.get("diagnostics") or [])

def test_update_data_only_adds_missing_calendar_year_row(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path / "append-year.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    for merged in list(cal.merged_cells.ranges):
        cal.unmerge_cells(str(merged))
    for row in range(1, cal.max_row + 1):
        for col in range(1, cal.max_column + 1):
            cal.cell(row, col).value = None
    for i, m in enumerate(["January","February","March","April","May","June","July","August","September","October","November","December"], start=3):
        cal.cell(1, i).value = m
    cal.merge_cells("A2:A3"); cal["A2"]=2026; cal["B2"]="P/L %"; cal["B3"]="Total Trades"
    wb.save(p)
    wb.close()
    snap = {"items":[{"id":"t1","row_type":"trade","account":"BYBIT DEMO","symbol":"BTCUSDT","side":"BUY","open_time":"2027-01-05","close_time":"2027-01-05","result_pct":2.0}],
            "stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},
            "balances":[{"account_label":"BYBIT DEMO","balance":100.0,"currency":"USDT","as_of":"2026-05-16"}]}
    res = update_master_journal_workbook_data_only(p, snap); Path(res["candidate_path"]).replace(p)
    out = load_workbook(p, data_only=True)["P&L Calendar"]
    assert list(out.merged_cells.ranges) == []
    assert [out.cell(1, col).value for col in range(2, 4)] == [2026, 2027]
    assert _calendar_month_cell(out, 2027, "January").value == "2.00%, R N/A, 1 trade"
    assert not any(str(out.cell(row, 1).value or "").endswith(" Trades") for row in range(2, out.max_row + 1))

def test_instrument_leaders_custom_layout_populates_values(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path / "leaders-layout.xlsx"
    wb = Workbook(); d = wb.active; d.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); cal = wb.create_sheet("P&L Calendar")
    d["A1"]="Account Balances"; d["A2"]="Account"; d["B2"]="Balance"; d["C2"]="Currency"; d["A3"]="BYBIT DEMO"
    d["G1"]="Overall"; d["J1"]="FX"; d["M1"]="Crypto"; d["A11"]="Instrument leaders"; d["G12"]="Winners"; d["G17"]="Losers"; d["G22"]="Drawdown"
    d["A12"]="Metric"; d["B12"]="Symbol"; d["C12"]="Wins"; d["D12"]="Losses"; d["E12"]="Trades"
    labels=["Overall most wins","Overall most losses","FX most wins","FX most losses","Crypto most wins","Crypto most losses"]
    for i, lbl in enumerate(labels, start=13): d.cell(i,1).value=lbl
    for i,m in enumerate(["January","February","March","April","May","June","July","August","September","October","November","December"], start=3): cal.cell(1,i).value=m
    cal.merge_cells("A2:A3"); cal["A2"]=2026; cal["B2"]="P/L %"; cal["B3"]="Total Trades"
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"items":[{"id":"t1","row_type":"trade","close_time":"2026-05-01","result_pct":1.0}],
          "stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"duration":{},"leaders":{
              "most_wins_instrument":{"symbol":"EURUSD","wins":5,"losses":1,"trades":6},
              "most_losses_instrument":{"symbol":"BTCUSDT","wins":1,"losses":5,"trades":6},
              "fx_most_wins_instrument":{"symbol":"EURUSD","wins":5,"losses":1,"trades":6},
              "fx_most_losses_instrument":{"symbol":"GBPUSD","wins":1,"losses":5,"trades":6},
              "crypto_most_wins_instrument":{"symbol":"ETHUSDT","wins":4,"losses":2,"trades":6},
              "crypto_most_losses_instrument":{"symbol":"SOLUSDT","wins":1,"losses":5,"trades":6},
          }}},
          "balances":[{"account_label":"BYBIT DEMO","balance":100.0,"currency":"USDT"}]}
    res=update_master_journal_workbook_data_only(p,snap); Path(res["candidate_path"]).replace(p)
    out=load_workbook(p)[STATS1_SHEET]
    assert all(out.cell(row, col).value in (None, "") for row in range(11, 19) for col in range(1, 6))
    assert res["diagnostics"].get("cleared_stats2_instrument_leaders_table") is True

def test_legacy_all_trades_migrates_to_trade_log(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only, build_master_journal_workbook
    p = tmp_path / "legacy.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    wb["Trade Log"].title = "All Trades"
    wb.save(p)
    snap = sample_snapshot()
    res=update_master_journal_workbook_data_only(p,snap)
    assert res["ok"] is True
    assert res["diagnostics"].get("migrated_trade_log_sheet") is True
    Path(res["candidate_path"]).replace(p)
    out=load_workbook(p)
    assert "Trade Log" in out.sheetnames and "All Trades" not in out.sheetnames
    out.close()

def test_both_all_trades_and_trade_log_fails_ambiguous(tmp_path: Path):
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    from openpyxl import Workbook
    p = tmp_path / "ambiguous.xlsx"
    wb = Workbook(); wb.remove(wb.active)
    wb.create_sheet("Dashboard"); wb.create_sheet("All Trades"); wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    _ensure_trade_log_headers(wb); wb.save(p)
    snap={"items":[],"stats":{"totals":{},"groups":{"by_market":{"overall":{},"fx":{},"crypto":{}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[]}
    with pytest.raises(RuntimeError, match="ambiguous trade sheets"):
        update_master_journal_workbook_data_only(p,snap)


def test_update_data_only_overwrites_stale_dashboard_account_balances_with_zero(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    stale = sample_snapshot()
    stale["balances"] = [
        {"account_label": "PEPPERSTONE DEMO", "balance": 4.78, "currency": "AUD", "as_of": "2026-05-10"},
        {"account_label": "BINANCE", "balance": 396.65720524, "currency": "USDT", "as_of": "2026-05-10"},
    ]
    build_master_journal_workbook(stale, out)
    snap = sample_snapshot()
    snap["balances"] = [
        {"account_label": "PEPPERSTONE DEMO", "balance": 0, "currency": "AUD", "as_of": "2026-05-11", "balance_source": "broker_account_summary"},
        {"account_label": "BINANCE", "balance": 0, "currency": "USDT", "as_of": "2026-05-11", "balance_source": "broker_account_summary"},
    ]
    res = update_master_journal_workbook_data_only(out, snap)
    Path(res["candidate_path"]).replace(out)
    wb = load_workbook(out, data_only=True)
    assert wb.sheetnames[:len(SHEET_ORDER)] == SHEET_ORDER
    assert _sheetnames_without_target_r_metadata(wb)[len(SHEET_ORDER):] == expected_report_sheet_names(snap)
    vals = _dashboard_account_balances(wb[STATS2_SHEET])
    assert vals["PEPPERSTONE DEMO"][0] == 0
    assert vals["BINANCE"][0] == 0
    wb.close()


def test_infer_trade_duration_rounds_to_nearest_second():
    from tools.master_journal_workbook import _infer_trade_duration_seconds
    assert _infer_trade_duration_seconds({"row_type":"trade","trade_duration_seconds":60.1}) == 60
    assert _infer_trade_duration_seconds({"row_type":"trade","trade_duration_seconds":60.5}) == 61
    assert _infer_trade_duration_seconds({"row_type":"trade","trade_duration_seconds":0.2}) == 1
    assert _infer_trade_duration_seconds({"row_type":"trade","trade_duration_seconds":60}) == 60


def test_canonicalize_and_dedupe_balances_prefers_cashflow_anchor():
    from tools.master_journal_workbook import _canonicalize_and_dedupe_balances
    balances = [
        {"account_label": "Bybit Demo", "balance": 369.64962148, "currency": "USDT", "balance_source": "trade_timeline", "as_of": "2026-05-26T01:00:00Z"},
        {"account_label": "Bybit Demo", "balance": 319.8339282399999, "currency": "USDT", "balance_source": "cashflow_anchor_plus_trades", "as_of": "2026-05-26T02:00:00Z"},
    ]
    deduped = _canonicalize_and_dedupe_balances(balances)
    assert len(deduped) == 1
    assert deduped[0]["balance"] == 319.8339282399999


def test_canonicalize_balances_prefers_cashflow_zero_over_stale_authoritative_trade():
    from tools.master_journal_workbook import _canonicalize_and_dedupe_balances
    balances = _canonicalize_and_dedupe_balances([
        {'account_label':'BINANCE','balance':396.65720524,'currency':'USDT','balance_source':'authoritative_trade_balance','as_of':'2020-10-24T02:18:00'},
        {'account_label':'BINANCE','balance':0,'currency':'USDT','balance_source':'cashflow_anchor_plus_trades','as_of':'2020-10-26T00:00:00'},
    ])
    assert len(balances) == 1
    assert balances[0]['balance'] == 0
    assert balances[0]['balance_source'] == 'cashflow_anchor_plus_trades'


def test_canonicalize_balances_prefers_pepperstone_demo_cashflow_zero_over_stale_trade_variants():
    from tools.master_journal_workbook import _canonicalize_and_dedupe_balances
    balances = _canonicalize_and_dedupe_balances([
        {'account_label':'Pepperstone Demo','balance':4.78,'currency':'AUD','balance_source':'authoritative_trade_balance','as_of':'2018-07-25T23:00:00'},
        {'account_label':'pepperstone_demo','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades','as_of':'2018-07-26T00:00:00'},
        {'account_label':'PEPPERSTONE-DEMO','balance':None,'currency':'AUD','balance_source':'timeline_missing','as_of':'2018-07-27T00:00:00'},
    ])
    assert len(balances) == 1
    assert balances[0]['account_label'] == 'PEPPERSTONE DEMO'
    assert balances[0]['account'] == 'PEPPERSTONE DEMO'
    assert balances[0]['balance'] == 0
    assert balances[0]['currency'] == 'AUD'
    assert balances[0]['balance_source'] == 'cashflow_anchor_plus_trades'


def test_update_data_only_verifies_dashboard_binance_zero_balance(tmp_path: Path):
    from tools.master_journal_workbook import build_master_journal_workbook, update_master_journal_workbook_data_only
    p = tmp_path / 'Trading Journal.xlsx'
    stale = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'BINANCE','balance':396.65720524,'currency':'USDT','balance_source':'authoritative_trade_balance'}]}
    build_master_journal_workbook(stale, p)
    fresh = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'BINANCE','balance':0,'currency':'USDT','balance_source':'cashflow_anchor_plus_trades','as_of':'2020-10-26T00:00:00'}]}
    result = update_master_journal_workbook_data_only(p, fresh)
    assert result['ok'] is True
    assert 'BINANCE' in result['diagnostics']['account_balance_verified']
    candidate = Path(result['candidate_path'])
    wb = load_workbook(candidate, data_only=True)
    try:
        values = _dashboard_account_balances(wb[STATS2_SHEET])
        assert values['BINANCE'][0] == 0
    finally:
        wb.close()


def test_update_data_only_overwrites_stale_pepperstone_demo_balance_with_zero(tmp_path: Path):
    from tools.master_journal_workbook import build_master_journal_workbook, update_master_journal_workbook_data_only
    p = tmp_path / 'Trading Journal.xlsx'
    stale = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'Pepperstone Demo','balance':4.78,'currency':'AUD','balance_source':'authoritative_trade_balance'}]}
    build_master_journal_workbook(stale, p)
    fresh = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'pepperstone_demo','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades','as_of':'2018-07-26T00:00:00'}]}
    result = update_master_journal_workbook_data_only(p, fresh)
    assert result['ok'] is True
    assert 'PEPPERSTONE DEMO' in result['diagnostics']['account_balance_verified']
    candidate = Path(result['candidate_path'])
    wb = load_workbook(candidate, data_only=True)
    try:
        values = _dashboard_account_balances(wb[STATS2_SHEET])
        assert values['PEPPERSTONE DEMO'] == (0, 'AUD')
    finally:
        wb.close()


def test_update_data_only_fails_if_pepperstone_demo_balance_remains_stale(tmp_path: Path, monkeypatch):
    import tools.master_journal_workbook as mjw
    from tools.master_journal_workbook import build_master_journal_workbook, update_master_journal_workbook_data_only
    p = tmp_path / 'Trading Journal.xlsx'
    stale = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'Pepperstone Demo','balance':4.78,'currency':'AUD','balance_source':'authoritative_trade_balance'}]}
    build_master_journal_workbook(stale, p)
    real_write = mjw._write_value_preserving_cell

    def _block_pepperstone_demo_balance_write(ws, row, col, value):
        if value == 0 and str(ws.cell(row, col - 1).value or '').strip().upper() == 'PEPPERSTONE DEMO':
            return False
        return real_write(ws, row, col, value)

    monkeypatch.setattr(mjw, '_write_value_preserving_cell', _block_pepperstone_demo_balance_write)
    fresh = {'items': [], 'stats': {'totals': {}, 'groups': {}}, 'balances': [{'account_label':'PEPPERSTONE DEMO','balance':0,'currency':'AUD','balance_source':'cashflow_anchor_plus_trades','as_of':'2018-07-26T00:00:00'}]}
    result = update_master_journal_workbook_data_only(p, fresh)
    assert result['ok'] is False
    assert result['error'] == 'dashboard_account_balance_verification_failed'
    mismatches = result['diagnostics']['account_balance_mismatches']
    assert len(mismatches) == 1
    assert mismatches[0]['account'] == 'PEPPERSTONE DEMO'
    assert mismatches[0]['expected'] == 0.0
    assert mismatches[0]['actual'] == 4.78
    assert isinstance(mismatches[0]['row'], int)

def test_update_data_only_writes_overall_fx_crypto_streak_metrics(tmp_path: Path):
    from openpyxl import Workbook
    from tools.master_journal_workbook import update_master_journal_workbook_data_only
    p = tmp_path / "streaks.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"; wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["A1"] = "Overall"; ws["D1"] = "FX"; ws["G1"] = "Crypto"; ws["J1"] = "Winners"; ws["J8"] = "Losers"; ws["J14"] = "Drawdown"; ws["M1"] = "Instrument leaders"; ws["T1"] = "Account Balances"
    for col in ("A", "D", "G"):
        ws[f"{col}2"] = "Winning Streak"
        ws[f"{col}3"] = "Losing Streak"
    ws["T2"] = "Account"; ws["U2"] = "Balance"; ws["V2"] = "Currency"; ws["T3"] = "BINANCE"
    _ensure_trade_log_headers(wb)
    for row in range(TRADE_LOG_DATA_START_ROW, TRADE_LOG_DATA_START_ROW + 2):
        wb["Trade Log"].row_dimensions[row].height = 15
    wb.save(p); wb.close()
    snap = {"stats":{"totals":{},"groups":{"by_market":{"overall":{"winning_streak":4,"losing_streak":3},"fx":{"winning_streak":2,"losing_streak":1},"crypto":{"winning_streak":5,"losing_streak":6}},"risk_expectancy":{},"leaders":{},"duration":{}}},"balances":[{"account_label":"BINANCE","balance":0,"currency":"USDT"}]}
    res = update_master_journal_workbook_data_only(p, snap)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(p)
    out = load_workbook(p)[STATS1_SHEET]
    assert out["B2"].value == 4 and out["B3"].value == 3
    assert out["E2"].value == 2 and out["E3"].value == 1
    assert out["H2"].value == 5 and out["H3"].value == 6



def test_read_master_journal_source_uses_read_only_workbook(monkeypatch, tmp_path):
    from tools import master_journal_workbook as mjw
    from tools.master_journal_workbook import build_master_journal_workbook
    path = tmp_path / 'Trading Journal.xlsx'
    build_master_journal_workbook({'items': [{'id': 't1', 'row_type': 'trade', 'account': 'BINANCE', 'symbol': 'BTCUSDT', 'side': 'BUY', 'open_time': '2026-01-01', 'close_time': '2026-01-01'}], 'stats': {'totals': {}, 'groups': {}}, 'balances': []}, path)
    real_load = mjw.load_workbook
    calls = []
    def wrapped_load_workbook(*args, **kwargs):
        calls.append(kwargs)
        return real_load(*args, **kwargs)
    monkeypatch.setattr(mjw, 'load_workbook', wrapped_load_workbook)
    payload = mjw.read_master_journal_source(path)
    assert payload['items']
    assert calls and calls[0].get('read_only') is True
    assert calls[0].get('data_only') is True


def test_read_master_journal_source_distance_percent_format_is_source_aware(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / "distance_percent.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Open Time", "Close Time", "Account", "Symbol", "Side", "Stop Loss Distance", "Target Distance", "Row ID"])
    ws.append(["2026-01-01", "2026-01-01", "OANDA DEMO", "EURUSD", "BUY", 0.01, 1.0, "pct-row"])
    ws.cell(2, 6).number_format = "0.00%"
    ws.cell(2, 7).number_format = "General"
    wb.save(p)
    out = read_master_journal_source(p)
    row = next(r for r in out["items"] if r["id"] == "pct-row")
    assert row["stop_loss_distance_pct"] == pytest.approx(1.0)
    assert row["target_distance_pct"] == pytest.approx(1.0)


def _target_r_roundtrip_fx_rows(count: int = 5) -> list[dict]:
    return [
        {
            "id": f"fx-target-{idx}",
            "row_type": "trade",
            "asset_class": "fx",
            "account": "OANDA DEMO",
            "symbol": "EURUSD" if idx % 2 else "GBPUSD",
            "side": "BUY",
            "open_time": f"2026-01-{idx:02d}T00:00:00Z",
            "close_time": f"2026-01-{idx:02d}T01:00:00Z",
            "entry_price": 1.1,
            "exit_price": 1.1 + (0.001 * (1.0 + (idx / 10.0))),
            "stop_loss": 1.099,
            "take_profit": 1.102,
            "planned_entry_price": 1.1,
            "planned_stop_price": 1.099,
            "planned_target_price": 1.102,
            "qty": 0.1,
            "qty_raw": 10000,
            "qty_unit": "lots",
            "net_profit": 15.0 * (1.0 + (idx / 10.0)),
            "currency": "AUD",
            "original_loss_conversion_factor": 1.5,
            "original_loss_conversion_factor_source": "homeConversionFactors.lossQuoteHome.factor",
            "original_loss_conversion_factor_time": f"2026-01-{idx:02d}T00:00:00Z",
            "original_open_transaction_id": f"open-{idx}",
        }
        for idx in range(1, count + 1)
    ]


def _target_r_recommendation_cells(path: Path) -> dict:
    wb = load_workbook(path, data_only=True)
    try:
        stats1 = wb[STATS1_SHEET]
        target_recommendation_row = _stats1_recommendation_row_after_metric(
            stats1, "Max target %"
        )
        assert target_recommendation_row is not None
        stats1_recs = tuple(stats1.cell(target_recommendation_row, col).value for col in (2, 3, 4))
        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        symbol_recs = {
            str(symbols.cell(row, headers["Symbol"]).value or "").strip().upper(): symbols.cell(row, headers[TARGET_RECOMMENDATION_HEADER]).value
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
            if str(symbols.cell(row, headers["Symbol"]).value or "").strip()
        }
        return {"stats1": stats1_recs, "symbols": symbol_recs}
    finally:
        wb.close()


def _visible_workbook_layout_signature(path: Path) -> dict:
    from tools import master_journal_workbook as mjw

    wb = load_workbook(path, data_only=False)
    try:
        visible_names = [name for name in wb.sheetnames if name != TARGET_R_METADATA_SHEET]
        signature = {"sheetnames": visible_names}
        for name in visible_names:
            ws = wb[name]
            max_style_row = min(ws.max_row or 1, 6)
            max_style_col = min(ws.max_column or 1, 8)
            formulas = {}
            for row in ws.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        formulas[cell.coordinate] = cell.value
            signature[name] = {
                "freeze": ws.freeze_panes,
                "filter": ws.auto_filter.ref if ws.auto_filter else None,
                "merged": sorted(str(rng) for rng in ws.merged_cells.ranges),
                "widths": {key: dim.width for key, dim in ws.column_dimensions.items() if dim.width is not None},
                "heights": {key: dim.height for key, dim in ws.row_dimensions.items() if dim.height is not None},
                "formulas": formulas,
                "styles": {
                    (row, col): mjw._style_signature(ws.cell(row, col))
                    for row in range(1, max_style_row + 1)
                    for col in range(1, max_style_col + 1)
                },
            }
        return signature
    finally:
        wb.close()


def test_target_r_metadata_sheet_is_not_created_and_legacy_sheet_is_removed(tmp_path: Path):
    rows = _target_r_roundtrip_fx_rows()
    loss_row = dict(rows[0])
    loss_row.update({"id": "fx-target-loss", "net_profit": -15.0, "exit_price": 1.099})
    rows.append(loss_row)
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook({"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, out)

    wb = load_workbook(out)
    try:
        assert TARGET_R_METADATA_SHEET not in wb.sheetnames
        wb.create_sheet(TARGET_R_METADATA_SHEET)
        wb[TARGET_R_METADATA_SHEET].sheet_state = "veryHidden"
        wb.save(out)
    finally:
        wb.close()

    parsed = read_master_journal_source(out)
    assert "original_loss_conversion_factor" not in parsed["items"][0]
    assert "original_open_transaction_id" not in parsed["items"][0]

    result = update_master_journal_workbook_data_only(
        out,
        {"items": parsed["items"], "stats": {"totals": {}, "groups": {}}, "balances": []},
    )
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)

    final_wb = load_workbook(out, data_only=True)
    try:
        assert TARGET_R_METADATA_SHEET not in final_wb.sheetnames
    finally:
        final_wb.close()


def test_visible_row_ids_survive_visible_rows_move_without_target_r_metadata(tmp_path: Path):
    rows = _target_r_roundtrip_fx_rows(2)
    out = tmp_path / "metadata-moved.xlsx"
    build_master_journal_workbook({"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, out)

    wb = load_workbook(out)
    ws = wb["Trade Log"]
    row_a = TRADE_LOG_DATA_START_ROW
    row_b = TRADE_LOG_DATA_START_ROW + 1
    for col in range(1, ws.max_column + 1):
        ws.cell(row_a, col).value, ws.cell(row_b, col).value = ws.cell(row_b, col).value, ws.cell(row_a, col).value
    wb.save(out)
    wb.close()

    parsed = read_master_journal_source(out)
    by_id = {row["id"]: row for row in parsed["items"]}
    assert set(by_id) == {"fx-target-1", "fx-target-2"}
    assert all("original_open_transaction_id" not in row for row in parsed["items"])
    assert all("original_loss_conversion_factor" not in row for row in parsed["items"])


def test_source_ignores_legacy_target_r_metadata_and_diagnoses_visible_duplicate_ids(tmp_path: Path):
    rows = _target_r_roundtrip_fx_rows(2)
    duplicate_visible = tmp_path / "metadata-duplicate-visible.xlsx"
    build_master_journal_workbook({"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, duplicate_visible)
    wb = load_workbook(duplicate_visible)
    ws = wb["Trade Log"]
    row_id_col = _trade_log_header_map(ws)["Row ID"]
    ws.cell(TRADE_LOG_DATA_START_ROW + 1, row_id_col).value = "fx-target-1"
    wb.save(duplicate_visible)
    wb.close()
    parsed_duplicate = read_master_journal_source(duplicate_visible)
    assert parsed_duplicate["diagnostics"]["target_r_duplicate_trade_row_ids"] == ["fx-target-1"]
    assert all("original_loss_conversion_factor" not in row for row in parsed_duplicate["items"])

    legacy_metadata = tmp_path / "metadata-legacy-hidden.xlsx"
    build_master_journal_workbook({"items": rows[:1], "stats": {"totals": {}, "groups": {}}, "balances": []}, legacy_metadata)
    wb = load_workbook(legacy_metadata)
    ws = wb.create_sheet(TARGET_R_METADATA_SHEET)
    ws.sheet_state = "veryHidden"
    ws.append(["Row ID", "Payload JSON"])
    ws.append(["fx-target-1", '{"original_loss_conversion_factor":9.9,"original_open_transaction_id":"wrong"}'])
    wb.save(legacy_metadata)
    wb.close()
    parsed_legacy_metadata = read_master_journal_source(legacy_metadata)
    assert "target_r_metadata_duplicate_row_ids" not in parsed_legacy_metadata["diagnostics"]
    assert "original_loss_conversion_factor" not in parsed_legacy_metadata["items"][0]
    assert "original_open_transaction_id" not in parsed_legacy_metadata["items"][0]


def test_missing_target_r_metadata_still_allows_recorded_fx_price_r(tmp_path: Path):
    from tools.master_journal_workbook import _target_r_recommendation

    rows = _target_r_roundtrip_fx_rows()
    loss_row = dict(rows[0])
    loss_row.update({"id": "fx-target-loss", "net_profit": -15.0, "exit_price": 1.099})
    rows.append(loss_row)
    for row in rows:
        row.pop("original_loss_conversion_factor", None)
        row.pop("original_loss_conversion_factor_source", None)
        row.pop("original_loss_conversion_factor_time", None)
        row.pop("original_open_transaction_id", None)
    out = tmp_path / "metadata-missing.xlsx"
    build_master_journal_workbook({"items": rows, "stats": {"totals": {}, "groups": {}}, "balances": []}, out)
    wb = load_workbook(out)
    if TARGET_R_METADATA_SHEET in wb.sheetnames:
        del wb[TARGET_R_METADATA_SHEET]
    wb.save(out)
    wb.close()

    risk = _target_r_recommendation(read_master_journal_source(out)["items"])

    assert risk["eligible_target_r_wins"] == 5
    assert risk["eligible_target_r_losses"] == 1
    assert risk["target_recommendation"].startswith(("Increase target", "Decrease target"))
    assert risk["target_r_calculation_method_counts"]["price_captured_r_from_original_plan"] == 5
    assert risk["target_r_winning_exclusion_reasons"] == {}
    assert risk["target_r_winning_exclusion_reasons_by_market"]["fx"] == {}


def test_generated_trade_log_distance_fraction_displays_one_percent(tmp_path: Path):
    out = tmp_path / "one_percent.xlsx"
    snap = sample_snapshot()
    snap["items"] = [{
        "id": "onepct", "row_type": "trade", "account": "OANDA DEMO", "symbol": "EURUSD",
        "side": "BUY", "open_time": "2026-01-01", "close_time": "2026-01-01",
        "entry_price": 100.0, "stop_loss": 99.0, "take_profit": 101.0,
        "net_profit": 1.0, "result_pct": 1.0,
    }]
    build_master_journal_workbook(snap, out)
    ws = load_workbook(out)["Trade Log"]
    stop_distance = ws.cell(_trade_data_row(), _header_col(ws, "Stop Loss Distance"))
    target_distance = ws.cell(_trade_data_row(), _header_col(ws, "Target Distance"))
    assert stop_distance.value == pytest.approx(0.01)
    assert stop_distance.number_format == "0.00%"
    assert target_distance.value == pytest.approx(0.01)
    assert target_distance.number_format == "0.00%"


def test_recommendations_are_removed_from_trade_log_and_kept_in_symbols_and_stats1(tmp_path: Path):
    out = tmp_path / "recommendations.xlsx"
    snap = sample_snapshot()
    snap["items"] = [
        {
            "id": f"eur-win-{idx}", "row_type": "trade", "account": "OANDA DEMO",
            "asset_class": "fx", "symbol": "EURUSD", "side": "BUY",
            "open_time": f"2026-01-{idx:02d}", "close_time": f"2026-01-{idx:02d}",
            "entry_price": 100.0, "exit_price": 100.0 + (10.0 * r_multiple),
            "stop_loss": 99.0, "take_profit": 140.0,
            "planned_entry_price": 100.0, "planned_stop_price": 90.0, "planned_target_price": 140.0,
            "net_profit": 10.0 * r_multiple, "result_pct": 1.0, "r_multiple": r_multiple,
            "original_risk_amount": 10.0,
            "original_risk_currency": "AUD",
        }
        for idx, r_multiple in enumerate([2.4, 2.5, 2.7, 3.0, 3.1, 3.4, 3.6, 4.8], start=1)
    ] + [
        {
            "id": "eur-loss", "row_type": "trade", "account": "OANDA DEMO",
            "asset_class": "fx", "symbol": "EURUSD", "side": "BUY",
            "open_time": "2026-01-20", "close_time": "2026-01-20",
            "entry_price": 100.0, "exit_price": 95.0, "stop_loss": 98.0, "take_profit": 104.0,
            "planned_entry_price": 100.0, "planned_stop_price": 80.0, "planned_target_price": 140.0,
            "net_profit": -5.0, "result_pct": -0.5, "r_multiple": -0.5,
        },
    ]
    snap["stats"]["by_instrument"] = [
        {
            "symbol": "EURUSD", "asset_class": "fx", "total_trades": 9,
            "wins": 8, "losses": 1, "break_even": 0,
            "long_trades": 9, "short_trades": 0,
            "avg_sl_pct_wins": 1.0, "avg_sl_pct_losses": 2.0,
            "avg_tp_pct_wins": 40.0, "avg_tp_pct_losses": 4.0,
        }
    ]
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    trade_log = wb["Trade Log"]
    trade_headers = _trade_log_header_map(trade_log)
    assert STOP_RECOMMENDATION_HEADER not in trade_headers
    assert TARGET_RECOMMENDATION_HEADER not in trade_headers

    symbols = wb[SYMBOLS_SHEET]
    symbol_headers = _instrument_averages_header_map(symbols)
    assert symbol_headers[STOP_RECOMMENDATION_HEADER] == symbol_headers["Avg stop % (L)"] + 1
    assert symbol_headers[TARGET_RECOMMENDATION_HEADER] == symbol_headers["Avg target % (L)"] + 1
    assert symbols.cell(INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, symbol_headers[STOP_RECOMMENDATION_HEADER]).value == "Recommendation"
    assert symbols.cell(INSTRUMENT_AVERAGES_FILTER_HEADER_ROW, symbol_headers[TARGET_RECOMMENDATION_HEADER]).value == "Recommendation"
    expected_stop = "Decrease stop — Recommended: 10.00% (10.00 pp below loss average)"
    assert symbols.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, symbol_headers[STOP_RECOMMENDATION_HEADER]).value == expected_stop
    assert symbols.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, symbol_headers[TARGET_RECOMMENDATION_HEADER]).value == "Decrease target \u2014 Recommended: 3.25R (current median: 4.0R)"
    assert _cell_fill_rgb(symbols.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, symbol_headers[STOP_RECOMMENDATION_HEADER])) not in {"FFF2CC", PROFIT_FILL, LOSS_FILL}
    assert _cell_fill_rgb(symbols.cell(INSTRUMENT_AVERAGES_DATA_START_ROW, symbol_headers[TARGET_RECOMMENDATION_HEADER])) not in {"FFF2CC", PROFIT_FILL, LOSS_FILL}

    stats1 = wb[STATS1_SHEET]
    recommendation_rows = [
        row for row in range(1, stats1.max_row + 1)
        if str(stats1.cell(row, 1).value or "").strip() == "Recommendation"
    ]
    assert len(recommendation_rows) >= 2
    assert [stats1.cell(recommendation_rows[0], col).value for col in (2, 3, 4)] == [expected_stop, expected_stop, None]
    assert [stats1.cell(recommendation_rows[1], col).value for col in (2, 3, 4)] == [
        "Decrease target \u2014 Recommended: 3.25R (current median: 4.0R)",
        "Decrease target \u2014 Recommended: 3.25R (current median: 4.0R)",
        None,
    ]
    wb.close()


def test_distance_recommendations_ignore_capital_returns(tmp_path: Path):
    """Stop and target recommendations follow original price/R inputs, not P/L size."""
    rows = []
    symbols = (("EURUSD", "fx", 1.0), ("GBPUSD", "fx", 1.0),
               ("BTCUSDT", "crypto", 100.0), ("ETHUSDT", "crypto", 100.0))
    for symbol, market, entry in symbols:
        winner_stop = entry * (1 - 0.0067)
        loser_stop = entry * (1 - 0.0111)
        target = entry * 1.02
        for index, realized_r in enumerate((2.0, 2.1, 2.2, 2.3), start=1):
            rows.append({
                "id": f"{symbol}-win-{index}", "row_type": "trade",
                "asset_class": market, "account": "SYNTHETIC", "symbol": symbol,
                "side": "BUY", "open_time": f"2026-02-{index:02d}T00:00:00Z",
                "close_time": f"2026-02-{index:02d}T01:00:00Z",
                "entry_price": entry, "stop_loss": winner_stop, "take_profit": target,
                "planned_entry_price": entry, "planned_stop_price": winner_stop,
                "planned_target_price": target, "net_profit": 20.0 + index,
                "result_pct": 0.5 + index / 10, "r_multiple": realized_r,
            })
        for index in range(1, 3):
            rows.append({
                "id": f"{symbol}-loss-{index}", "row_type": "trade",
                "asset_class": market, "account": "SYNTHETIC", "symbol": symbol,
                "side": "BUY", "open_time": f"2026-03-{index:02d}T00:00:00Z",
                "close_time": f"2026-03-{index:02d}T01:00:00Z",
                "entry_price": entry, "stop_loss": loser_stop, "take_profit": target,
                "planned_entry_price": entry, "planned_stop_price": loser_stop,
                "planned_target_price": target, "net_profit": -75.0 * index,
                "result_pct": -0.75, "r_multiple": -1.0,
            })

    changed_returns = deepcopy(rows)
    for row in changed_returns:
        if row["net_profit"] > 0:
            row["net_profit"] *= 37.0
            row["result_pct"] *= 19.0
        else:
            row["net_profit"] *= 11.0
            row["result_pct"] *= 23.0

    scopes = (
        ("overall", rows, "overall"),
        ("fx", [row for row in rows if row["asset_class"] == "fx"], "standard"),
        ("crypto", [row for row in rows if row["asset_class"] == "crypto"], "standard"),
        ("EURUSD", [row for row in rows if row["symbol"] == "EURUSD"], "standard"),
        ("BTCUSDT", [row for row in rows if row["symbol"] == "BTCUSDT"], "standard"),
    )
    for label, scoped_rows, algorithm_scope in scopes:
        before = mjw._distance_recommendation_summary(scoped_rows, scope=algorithm_scope)
        scoped_ids = {row["id"] for row in scoped_rows}
        changed_rows = [row for row in changed_returns if row["id"] in scoped_ids]
        after = mjw._distance_recommendation_summary(changed_rows, scope=algorithm_scope)
        assert before[STOP_RECOMMENDATION_HEADER] == after[STOP_RECOMMENDATION_HEADER], label
        assert before[TARGET_RECOMMENDATION_HEADER] == after[TARGET_RECOMMENDATION_HEADER], label
        assert before["stop_loss_winner_mean_pct"] == pytest.approx(0.67)
        assert before["stop_loss_loser_mean_pct"] == pytest.approx(1.11)
        assert before["stop_loss_recommended_pct"] == pytest.approx(0.67)
        assert "0.44 pp below loss average" in before[STOP_RECOMMENDATION_HEADER]
        assert before["target_r_recommended"] == after["target_r_recommended"]

    before_charts = mjw._prepare_recommendation_chart_bundle(rows, tmp_path / "Trading Journal.xlsx")
    after_charts = mjw._prepare_recommendation_chart_bundle(changed_returns, tmp_path / "Trading Journal.xlsx")
    assert before_charts["files"] == after_charts["files"]
    assert before_charts["links"] == after_charts["links"]
    for chart_name in ("overall-stop.html", "fx-stop.html", "crypto-stop.html"):
        chart = before_charts["files"][chart_name]
        assert 'data-recommended-value="0.67"' in chart
        assert "0.67%" in chart and "1.11%" in chart
        assert "Value (%)" in chart
    for chart_name in ("overall-target.html", "fx-target.html", "crypto-target.html"):
        assert "Value (R)" in before_charts["files"][chart_name]

    snapshot = sample_snapshot()
    snapshot["items"] = rows
    snapshot["stats"]["by_instrument"] = []
    workbook_path = tmp_path / "recommendation-units.xlsx"
    build_master_journal_workbook(snapshot, workbook_path, publish_recommendation_assets=False)
    wb = load_workbook(workbook_path, data_only=True)
    try:
        trade_log = wb["Trade Log"]
        headers = _trade_log_header_map(trade_log)
        loss_row = next(
            row for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
            if trade_log.cell(row, headers["Row ID"]).value == "EURUSD-loss-1"
        )
        # 1.11 percentage points is stored as a 0.0111 Excel fraction; the
        # separate -0.75% capital return is stored as -0.0075.
        assert trade_log.cell(loss_row, headers["Stop Loss Distance"]).value == pytest.approx(0.0111)
        assert trade_log.cell(loss_row, headers["Profit %"]).value == pytest.approx(-0.0075)
        assert trade_log.cell(loss_row, headers["Stop Loss Distance"]).number_format.endswith("%")
        assert trade_log.cell(loss_row, headers["Profit %"]).number_format.endswith("%")
    finally:
        wb.close()


def test_real_trading_journal_source_data_produces_numeric_target_recommendations():
    source = Path("journal") / "Trading Journal.xlsx"
    if not source.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    from tools.master_journal_workbook import _target_r_recommendation

    snap = read_master_journal_source(source)
    active_rows = [
        row for row in (snap.get("items") or [])
        if str(row.get("row_type") or "trade").strip().lower() == "trade" and not row.get("is_test_trade")
    ]
    groups = {
        "overall": active_rows,
        "fx": [row for row in active_rows if str(row.get("asset_class") or "").lower() == "fx"],
        "crypto": [row for row in active_rows if str(row.get("asset_class") or "").lower() == "crypto"],
        "EURUSD": [row for row in active_rows if str(row.get("symbol") or "").upper() == "EURUSD"],
        "USDJPY": [row for row in active_rows if str(row.get("symbol") or "").upper() == "USDJPY"],
        "BTCUSDT": [row for row in active_rows if str(row.get("symbol") or "").upper() == "BTCUSDT"],
        "ETHUSDT": [row for row in active_rows if str(row.get("symbol") or "").upper() == "ETHUSDT"],
    }
    for name, rows in groups.items():
        rec = _target_r_recommendation(rows)
        _assert_target_recommendation_is_numeric_or_insufficient(rec["target_recommendation"])
        if name in {"overall", "crypto", "BTCUSDT", "ETHUSDT"}:
            assert rec["target_recommendation"] != TARGET_RECOMMENDATION_INSUFFICIENT


def test_checked_in_trading_journal_has_no_direction_only_or_zero_target_recommendations():
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    wb = load_workbook(path, data_only=True)
    try:
        trade_headers = _trade_log_header_map(wb["Trade Log"])
        assert TARGET_RECOMMENDATION_HEADER not in trade_headers

        stats1 = wb[STATS1_SHEET]
        target_recommendation_row = _stats1_recommendation_row_after_metric(
            stats1, "Max target %"
        )
        if target_recommendation_row is not None:
            for col in (2, 3, 4):
                _assert_target_recommendation_is_numeric_or_insufficient(
                    stats1.cell(target_recommendation_row, col).value
                )

        symbols = wb[SYMBOLS_SHEET]
        symbol_headers = _instrument_averages_header_map(symbols)
        target_col = symbol_headers[TARGET_RECOMMENDATION_HEADER]
        symbol_col = symbol_headers["Symbol"]
        rec_by_symbol = {
            str(symbols.cell(row, symbol_col).value or "").strip().upper(): symbols.cell(row, target_col).value
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
        }
        for symbol in ("EURUSD", "USDJPY", "BTCUSDT", "ETHUSDT"):
            _assert_target_recommendation_is_numeric_or_insufficient(rec_by_symbol.get(symbol))
        for symbol in ("BTCUSDT", "ETHUSDT"):
            assert str(rec_by_symbol.get(symbol) or "").strip()
        assert any(not str(value or "").strip() for value in rec_by_symbol.values())
    finally:
        wb.close()


def test_checked_in_trading_journal_target_recommendations_match_backend_calculations():
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    from tools.master_journal_workbook import _target_r_recommendation

    snap = read_master_journal_source(path)
    active_rows = [
        row for row in (snap.get("items") or [])
        if str(row.get("row_type") or "trade").strip().lower() == "trade" and not row.get("is_test_trade")
    ]
    expected_by_group = {
        "overall": _target_r_recommendation(active_rows, scope="overall")["target_recommendation"],
        "fx": _target_r_recommendation([row for row in active_rows if str(row.get("asset_class") or "").lower() == "fx"])["target_recommendation"],
        "crypto": _target_r_recommendation([row for row in active_rows if str(row.get("asset_class") or "").lower() == "crypto"])["target_recommendation"],
    }
    expected_by_symbol = {
        symbol: _target_r_recommendation([row for row in active_rows if str(row.get("symbol") or "").upper() == symbol])["target_recommendation"]
        for symbol in ("BTCUSDT", "ETHUSDT")
    }

    wb = load_workbook(path, data_only=True)
    try:
        stats1 = wb[STATS1_SHEET]
        target_recommendation_row = _stats1_recommendation_row_after_metric(
            stats1, "Max target %"
        )
        if target_recommendation_row is not None:
            assert [
                stats1.cell(target_recommendation_row, col).value
                for col in (2, 3, 4)
            ] == [
                expected_by_group["overall"],
                expected_by_group["fx"],
                expected_by_group["crypto"],
            ]

        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        rec_by_symbol = {
            str(symbols.cell(row, headers["Symbol"]).value or "").strip().upper(): symbols.cell(row, headers[TARGET_RECOMMENDATION_HEADER]).value
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
        }
        for symbol, expected in expected_by_symbol.items():
            assert rec_by_symbol.get(symbol) == expected
    finally:
        wb.close()


def _git_workbook_fixture(commit: str, tmp_path: Path) -> Path:
    try:
        blob = subprocess.check_output(["git", "show", f"{commit}:journal/Trading Journal.xlsx"])
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        pytest.skip(f"baseline workbook {commit} is not available: {exc}")
    path = tmp_path / f"Trading Journal {commit}.xlsx"
    path.write_bytes(blob)
    return path


def _symbols_a1_at2_border_signatures(path: Path) -> dict:
    wb = load_workbook(path, data_only=False)
    try:
        symbols = wb[SYMBOLS_SHEET]
        return {
            (row, col): _border_signature(symbols.cell(row, col))
            for row in (1, 2)
            for col in range(1, 47)
        }
    finally:
        wb.close()


def _border_with_test_sides(border: Border, *, left: Side | None = None, right: Side | None = None) -> Border:
    return Border(
        left=copy(left if left is not None else border.left),
        right=copy(right if right is not None else border.right),
        top=copy(border.top),
        bottom=copy(border.bottom),
        diagonal=copy(border.diagonal),
        diagonal_direction=border.diagonal_direction,
        diagonalUp=border.diagonalUp,
        diagonalDown=border.diagonalDown,
        outline=border.outline,
        vertical=copy(border.vertical),
        horizontal=copy(border.horizontal),
        start=copy(border.start),
        end=copy(border.end),
    )


def _symbols_trade_log_formatting_signatures(path: Path) -> dict:
    wb = load_workbook(path, data_only=False)
    try:
        symbols = wb[SYMBOLS_SHEET]
        symbol_headers = _instrument_averages_header_map(symbols)
        symbol_last_col = max(symbol_headers.values())
        symbol_rows = range(1, symbols.max_row + 1)

        trade_log = wb["Trade Log"]
        trade_headers = _trade_log_header_map(trade_log)
        trade_last_col = max(trade_headers.values())
        trade_rows = range(1, trade_log.max_row + 1)

        return {
            "symbols_borders": {
                (row, col): _border_signature(symbols.cell(row, col))
                for row in symbol_rows
                for col in range(1, symbol_last_col + 1)
            },
            "symbols_row1_merges": sorted(
                str(rng) for rng in symbols.merged_cells.ranges if rng.min_row <= 2 and rng.max_row >= 1
            ),
            "symbols_widths": {
                get_column_letter(col): symbols.column_dimensions[get_column_letter(col)].width
                for col in range(1, symbol_last_col + 1)
            },
            "symbols_row_heights": {
                row: symbols.row_dimensions[row].height
                for row in symbol_rows
            },
            "trade_log_borders": {
                (row, col): _border_signature(trade_log.cell(row, col))
                for row in trade_rows
                for col in range(1, trade_last_col + 1)
            },
            "trade_log_fills": {
                (row, col): copy(trade_log.cell(row, col).fill)
                for row in trade_rows
                for col in range(1, trade_last_col + 1)
            },
            "trade_log_header_merges": sorted(
                str(rng) for rng in trade_log.merged_cells.ranges if rng.min_row <= TRADE_LOG_HEADER_ROWS
            ),
            "trade_log_widths": {
                get_column_letter(col): trade_log.column_dimensions[get_column_letter(col)].width
                for col in range(1, trade_last_col + 1)
            },
            "trade_log_row_heights": {
                row: trade_log.row_dimensions[row].height
                for row in trade_rows
            },
        }
    finally:
        wb.close()


def _symbols_cell_value(path: Path, coordinate: str) -> object:
    wb = load_workbook(path, data_only=False)
    try:
        return wb[SYMBOLS_SHEET][coordinate].value
    finally:
        wb.close()


def _external_workbook_package_artifacts(path: Path) -> dict[str, list[str]]:
    with zipfile.ZipFile(path) as package:
        members = set(package.namelist())
        workbook_root = ET.fromstring(package.read("xl/workbook.xml"))
        workbook_relationships = ET.fromstring(
            package.read("xl/_rels/workbook.xml.rels")
        )
        content_types = ET.fromstring(package.read("[Content_Types].xml"))

        external_reference_nodes = workbook_root.findall(
            f".//{{{_SPREADSHEETML_NAMESPACE}}}externalReference"
        )
        external_relationships = [
            str(relationship.attrib)
            for relationship in workbook_relationships.findall(
                f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
            )
            if str(relationship.attrib.get("Type") or "").endswith(
                ("/externalLink", "/externalLinkPath")
            )
        ]
        external_content_types = [
            str(node.attrib)
            for node in list(content_types)
            if "externallink" in str(node.attrib).casefold()
        ]
        obsolete_targets: list[str] = []
        for relationships_part in sorted(
            name for name in members if name.endswith(".rels")
        ):
            relationships_root = ET.fromstring(
                package.read(relationships_part)
            )
            for relationship in relationships_root.findall(
                f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
            ):
                decoded_target = unquote(
                    str(relationship.attrib.get("Target") or "")
                )
                if "forex journal.xlsx" in decoded_target.casefold():
                    obsolete_targets.append(
                        f"{relationships_part}:{decoded_target}"
                    )

    return {
        "parts": sorted(
            name
            for name in members
            if name.startswith("xl/externalLinks/")
        ),
        "external_references": [
            str(node.attrib) for node in external_reference_nodes
        ],
        "relationships": external_relationships,
        "content_types": external_content_types,
        "obsolete_targets": obsolete_targets,
    }


def _chart_formula_signature(path: Path) -> tuple[tuple[str, str], ...]:
    with zipfile.ZipFile(path) as package:
        return tuple(
            sorted(
                (
                    part_name,
                    str(formula.text or ""),
                )
                for part_name in package.namelist()
                if part_name.startswith("xl/charts/")
                and part_name.endswith(".xml")
                for formula in ET.fromstring(
                    package.read(part_name)
                ).findall(
                    f".//{{{_DRAWINGML_CHART_NAMESPACE}}}f"
                )
            )
        )


def _chart_ooxml_parts(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as package:
        return {
            part_name: package.read(part_name)
            for part_name in sorted(package.namelist())
            if part_name.startswith("xl/charts/")
        }


def _chart_relationship_signature(
    path: Path,
) -> tuple[tuple[str, str, str, str, str], ...]:
    relationships = []
    with zipfile.ZipFile(path) as package:
        for part_name in sorted(
            name for name in package.namelist() if name.endswith(".rels")
        ):
            root = ET.fromstring(package.read(part_name))
            for relationship in root.findall(
                f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
            ):
                relationship_type = str(
                    relationship.attrib.get("Type") or ""
                )
                if not relationship_type.rstrip("/").endswith("/chart"):
                    continue
                relationships.append((
                    part_name,
                    str(relationship.attrib.get("Id") or ""),
                    relationship_type,
                    str(relationship.attrib.get("Target") or ""),
                    str(relationship.attrib.get("TargetMode") or ""),
                ))
    return tuple(sorted(relationships))


def _add_test_chart_with_blank_axis_text(path: Path) -> None:
    from openpyxl.chart import LineChart, Reference

    wb = load_workbook(path, data_only=False)
    ws = wb[STATS1_SHEET]
    ws["Z250"] = 1
    ws["Z251"] = 2
    chart = LineChart()
    chart.add_data(Reference(ws, min_col=26, min_row=250, max_row=251))
    chart.x_axis.title = "Axis"
    chart.y_axis.title = "Value"
    ws.add_chart(chart, "Z253")
    wb.save(path)
    wb.close()
    with zipfile.ZipFile(path, "r") as source_package:
        chart_part = next(
            name
            for name in source_package.namelist()
            if name.startswith("xl/charts/") and name.endswith(".xml")
        )
        infos_and_payloads = [
            (info, source_package.read(info.filename))
            for info in source_package.infolist()
        ]
        package_comment = source_package.comment
    chart_payload = next(
        payload
        for info, payload in infos_and_payloads
        if info.filename == chart_part
    )
    assert b"<a:t>Axis</a:t>" in chart_payload
    chart_payload = chart_payload.replace(
        b"<a:t>Axis</a:t>", b"<a:t></a:t>", 1
    )
    rewritten = path.with_name(f".{path.name}.seed-chart.tmp")
    with zipfile.ZipFile(rewritten, "w") as target_package:
        target_package.comment = package_comment
        for info, payload in infos_and_payloads:
            target_package.writestr(
                info,
                chart_payload if info.filename == chart_part else payload,
            )
    rewritten.replace(path)


def _canonical_preservation_signature(path: Path) -> dict[str, object]:
    wb = load_workbook(path, data_only=False, keep_links=False)
    try:
        formula_cells: list[tuple[str, str, str]] = []
        label_cells: list[tuple[str, str, str]] = []
        cell_styles: list[tuple[str, int, int, tuple[int, ...]]] = []
        for ws in wb.worksheets:
            for (row, column), cell in ws._cells.items():
                value = cell.value
                if isinstance(value, str) and value.startswith("="):
                    formula_cells.append(
                        (ws.title, cell.coordinate, value)
                    )
                elif (
                    isinstance(value, str)
                    and (
                        ws.title != "Trade Log"
                        or row < TRADE_LOG_DATA_START_ROW
                    )
                ):
                    label_cells.append(
                        (ws.title, cell.coordinate, value)
                    )
                if cell.has_style:
                    cell_styles.append(
                        (
                            ws.title,
                            row,
                            column,
                            tuple(cell._style),
                        )
                    )

        return {
            "sheetnames": tuple(wb.sheetnames),
            "active": wb.active.title,
            "selected": tuple(
                ws.title
                for ws in wb.worksheets
                if ws.sheet_view.tabSelected
            ),
            "chart_counts": tuple(
                (ws.title, len(ws._charts)) for ws in wb.worksheets
            ),
            "freeze_panes": tuple(
                (ws.title, str(ws.freeze_panes or ""))
                for ws in wb.worksheets
            ),
            "filters": tuple(
                (ws.title, str(ws.auto_filter.ref or ""))
                for ws in wb.worksheets
            ),
            "merges": tuple(
                (
                    ws.title,
                    tuple(
                        sorted(
                            str(merged)
                            for merged in ws.merged_cells.ranges
                        )
                    ),
                )
                for ws in wb.worksheets
            ),
            "column_dimensions": tuple(
                (
                    ws.title,
                    tuple(
                        sorted(
                            (
                                key,
                                dimension.width,
                                dimension.hidden,
                                dimension.bestFit,
                            )
                            for key, dimension
                            in ws.column_dimensions.items()
                        )
                    ),
                )
                for ws in wb.worksheets
            ),
            "row_dimensions": tuple(
                (
                    ws.title,
                    tuple(
                        sorted(
                            (
                                key,
                                dimension.height,
                                dimension.hidden,
                            )
                            for key, dimension
                            in ws.row_dimensions.items()
                        )
                    ),
                )
                for ws in wb.worksheets
            ),
            "formulas": tuple(sorted(formula_cells)),
            "labels": tuple(sorted(label_cells)),
            "styles": tuple(sorted(cell_styles)),
            "manual_overrides": read_master_journal_manual_overrides(path),
            "chart_formulas": _chart_formula_signature(path),
        }
    finally:
        wb.close()


def _formula_error_cells(path: Path) -> list[str]:
    error_tokens = ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A")
    errors: set[str] = set()
    for data_only in (False, True):
        wb = load_workbook(path, data_only=data_only, read_only=True)
        try:
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        value = cell.value
                        if isinstance(value, str) and value.strip().upper().startswith(error_tokens):
                            errors.add(f"{ws.title}!{cell.coordinate}={value}")
        finally:
            wb.close()
    return sorted(errors)


def _symbols_duration_column_widths(path: Path) -> dict[str, float]:
    wb = load_workbook(path, data_only=False)
    try:
        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        return {
            header: float(
                symbols.column_dimensions[get_column_letter(headers[header])].width
            )
            for header in (
                "Shortest duration (DD:HH:MM:SS)",
                "Avg duration (DD:HH:MM:SS)",
                "Longest duration (DD:HH:MM:SS)",
                "Avg winning duration (DD:HH:MM:SS)",
                "Avg losing duration (DD:HH:MM:SS)",
            )
        }
    finally:
        wb.close()


def _assert_symbols_trade_log_layout_contract(
    path: Path,
    *,
    duration_border_exceptions: set[str] | None = None,
    expected_duration_widths: dict[str, float] | None = None,
) -> None:
    duration_border_exceptions = duration_border_exceptions or set()
    wb = load_workbook(path, data_only=False)
    try:
        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        merges = {str(rng) for rng in symbols.merged_cells.ranges}
        assert "AJ1:AM1" in merges
        assert "AN1:AQ1" in merges
        assert "AR1:AV1" not in merges
        for header in (
            "Shortest duration (DD:HH:MM:SS)",
            "Avg duration (DD:HH:MM:SS)",
            "Longest duration (DD:HH:MM:SS)",
            "Avg winning duration (DD:HH:MM:SS)",
            "Avg losing duration (DD:HH:MM:SS)",
        ):
            col = headers[header]
            letter = get_column_letter(col)
            assert f"{letter}1:{letter}2" in merges
            assert symbols.cell(1, col).value == header
            assert symbols.cell(2, col).value is None
            expected_width = (
                expected_duration_widths[header]
                if expected_duration_widths is not None
                else 43
            )
            assert symbols.column_dimensions[letter].width == expected_width

        longest_col = headers["Longest duration (DD:HH:MM:SS)"]
        winning_col = headers["Avg winning duration (DD:HH:MM:SS)"]
        losing_col = headers["Avg losing duration (DD:HH:MM:SS)"]
        for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1):
            for col, expected in (
                (longest_col, "thin"),
                (winning_col, "thin"),
                (losing_col, "thick"),
            ):
                cell = symbols.cell(row, col)
                if cell.coordinate not in duration_border_exceptions:
                    assert cell.border.right.style == expected

        trade_log = wb["Trade Log"]
        trade_last_col = max(_trade_log_header_map(trade_log).values())
        assert all(
            _cell_fill_rgb(trade_log.cell(row, col)) == ""
            for row in range(1, TRADE_LOG_HEADER_ROWS + 1)
            for col in range(1, trade_last_col + 1)
        )
        for cell in ("X1", "AC1"):
            assert trade_log[cell].border.right.style == "medium"
        for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1):
            assert trade_log.row_dimensions[row].height == TRADE_LOG_DATA_ROW_HEIGHT
    finally:
        wb.close()


def _open_save_reopen_cycle(path: Path) -> None:
    wb = load_workbook(path, data_only=False)
    wb.save(path)
    wb.close()
    reopened = load_workbook(path, data_only=False)
    reopened.close()


def test_40f2ef3_symbols_formatting_migration_repairs_manual_borders(tmp_path: Path):
    baseline_path = _git_workbook_fixture("772eedb", tmp_path)
    damaged_path = _git_workbook_fixture("40f2ef3", tmp_path)
    baseline_symbol_header_borders = _symbols_a1_at2_border_signatures(baseline_path)

    snapshot = sample_snapshot()
    result = update_master_journal_workbook_data_only(damaged_path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(damaged_path)
    _open_save_reopen_cycle(damaged_path)

    assert _symbols_a1_at2_border_signatures(damaged_path) == baseline_symbol_header_borders
    _assert_symbols_trade_log_layout_contract(damaged_path)

    wb = load_workbook(damaged_path, data_only=False)
    symbols = wb[SYMBOLS_SHEET]
    manual_side = Side(style="double", color="FFFF0000")
    symbols["AJ1"].border = _border_with_test_sides(symbols["AJ1"].border, left=manual_side)
    wb.save(damaged_path)
    wb.close()
    reopened = load_workbook(damaged_path, data_only=False)
    manual_signature = _border_signature(reopened[SYMBOLS_SHEET]["AJ1"])
    reopened.close()

    result = update_master_journal_workbook_data_only(damaged_path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(damaged_path)
    _open_save_reopen_cycle(damaged_path)
    reopened = load_workbook(damaged_path, data_only=False)
    assert _border_signature(reopened[SYMBOLS_SHEET]["AJ1"]) == manual_signature
    reopened.close()
    assert _formula_error_cells(damaged_path) == []


def test_5c88d4a_symbols_formatting_migration_repairs_manual_borders(tmp_path: Path):
    baseline_path = _git_workbook_fixture("772eedb", tmp_path)
    damaged_path = _git_workbook_fixture("5c88d4a", tmp_path)
    baseline_symbol_header_borders = _symbols_a1_at2_border_signatures(baseline_path)

    result = update_master_journal_workbook_data_only(damaged_path, sample_snapshot())
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(damaged_path)
    _open_save_reopen_cycle(damaged_path)

    assert _symbols_a1_at2_border_signatures(damaged_path) == baseline_symbol_header_borders
    _assert_symbols_trade_log_layout_contract(damaged_path)
    assert _formula_error_cells(damaged_path) == []


def test_checked_in_trading_journal_resync_preserves_symbols_and_trade_log_borders(tmp_path: Path):
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    baseline_path = _git_workbook_fixture("772eedb", tmp_path)
    baseline_symbol_header_borders = _symbols_a1_at2_border_signatures(baseline_path)
    source_duration_widths = _symbols_duration_column_widths(path)
    assert _symbols_a1_at2_border_signatures(path) == baseline_symbol_header_borders
    _assert_symbols_trade_log_layout_contract(
        path, expected_duration_widths=source_duration_widths
    )
    assert _formula_error_cells(path) == []

    work = tmp_path / "Trading Journal.xlsx"
    shutil.copy2(path, work)

    before = _symbols_trade_log_formatting_signatures(work)
    snapshot = sample_snapshot()
    for _ in range(2):
        result = update_master_journal_workbook_data_only(
            work,
            snapshot,
            preserve_existing_layout=True,
        )
        assert result["ok"] is True
        Path(result["candidate_path"]).replace(work)
        after = _symbols_trade_log_formatting_signatures(work)
        assert {key: value for key, value in after.items() if key != "trade_log_fills"} == {
            key: value for key, value in before.items() if key != "trade_log_fills"
        }

    _open_save_reopen_cycle(work)
    after = _symbols_trade_log_formatting_signatures(work)
    assert {key: value for key, value in after.items() if key != "trade_log_fills"} == {
        key: value for key, value in before.items() if key != "trade_log_fills"
    }
    assert _symbols_a1_at2_border_signatures(work) == baseline_symbol_header_borders
    _assert_symbols_trade_log_layout_contract(
        work, expected_duration_widths=source_duration_widths
    )
    assert _formula_error_cells(work) == []


def test_source_resync_preserves_manual_symbols_header_and_data_borders(tmp_path: Path):
    checked_in = Path("journal") / "Trading Journal.xlsx"
    if not checked_in.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    work = tmp_path / "Trading Journal manual borders.xlsx"
    shutil.copy2(checked_in, work)

    before = _symbols_trade_log_formatting_signatures(work)
    source_duration_widths = _symbols_duration_column_widths(work)
    wb = load_workbook(work, data_only=False)
    symbols = wb[SYMBOLS_SHEET]
    headers = _instrument_averages_header_map(symbols)
    trades_coordinate = f"{get_column_letter(headers['Trades'])}4"
    expected_trades = symbols[trades_coordinate].value
    symbols[trades_coordinate].value = -987654
    manual_side = Side(style="double", color="FFFF0000")
    symbols["AJ1"].border = _border_with_test_sides(symbols["AJ1"].border, left=manual_side)
    symbols["AT4"].border = _border_with_test_sides(symbols["AT4"].border, right=manual_side)
    wb.save(work)
    wb.close()
    _open_save_reopen_cycle(work)

    wb = load_workbook(work, data_only=False)
    expected_aj1_border = _border_signature(wb[SYMBOLS_SHEET]["AJ1"])
    expected_at4_border = _border_signature(wb[SYMBOLS_SHEET]["AT4"])
    wb.close()

    for attempt in range(2):
        source_snapshot = read_master_journal_source(work)
        result = update_master_journal_workbook_data_only(
            work,
            source_snapshot,
            preserve_existing_layout=True,
        )
        assert result["ok"] is True
        Path(result["candidate_path"]).replace(work)

        wb = load_workbook(work, data_only=False)
        symbols = wb[SYMBOLS_SHEET]
        assert _border_signature(symbols["AJ1"]) == expected_aj1_border
        assert _border_signature(symbols["AT4"]) == expected_at4_border
        wb.close()
        assert _symbols_cell_value(work, trades_coordinate) == expected_trades
        after = _symbols_trade_log_formatting_signatures(work)
        for key in (
            "trade_log_borders",
            "trade_log_header_merges",
            "trade_log_widths",
            "trade_log_row_heights",
        ):
            assert after[key] == before[key], f"Trade Log {key} drifted on resync {attempt + 1}"

    _open_save_reopen_cycle(work)
    wb = load_workbook(work, data_only=False)
    symbols = wb[SYMBOLS_SHEET]
    assert _border_signature(symbols["AJ1"]) == expected_aj1_border
    assert _border_signature(symbols["AT4"]) == expected_at4_border
    wb.close()
    assert _symbols_cell_value(work, trades_coordinate) == expected_trades
    _assert_symbols_trade_log_layout_contract(
        work,
        duration_border_exceptions={"AT4"},
        expected_duration_widths=source_duration_widths,
    )
    assert _formula_error_cells(work) == []


def test_checked_in_trading_journal_opc_relationship_integrity() -> None:
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    _assert_opc_relationship_integrity(path)


def test_checked_in_trading_journal_has_no_external_workbook_artifacts() -> None:
    from tools import master_journal_workbook as mjw

    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")

    assert mjw._external_workbook_formula_references(path) == []
    assert _external_workbook_package_artifacts(path) == {
        "parts": [],
        "external_references": [],
        "relationships": [],
        "content_types": [],
        "obsolete_targets": [],
    }


def test_checked_in_trading_journal_preserves_canonical_sheet_and_chart_layout() -> None:
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")

    wb = load_workbook(path, data_only=False, keep_links=False)
    try:
        assert wb.sheetnames == [
            STATS1_SHEET,
            STATS2_SHEET,
            SYMBOLS_SHEET,
            "Trade Log",
            "P&L Calendar",
            " SIM",
            REPORT_YEARLY_SHEET,
            *[str(year) for year in range(2018, 2027)],
        ]
        assert len(wb.sheetnames) == 16
        assert "Equity Curve" not in wb.sheetnames
        assert wb.active.title == STATS1_SHEET
        assert [
            ws.title
            for ws in wb.worksheets
            if ws.sheet_view.tabSelected
        ] == [STATS1_SHEET]
        assert len(wb[" SIM"]._charts) == 2
        assert sum(len(ws._charts) for ws in wb.worksheets) == 2
    finally:
        wb.close()

    assert set(_chart_formula_signature(path)) == {
        ("xl/charts/chart1.xml", "' SIM'!$A$9:$A$109"),
        ("xl/charts/chart1.xml", "' SIM'!$F$9:$F$109"),
        ("xl/charts/chart2.xml", "' SIM'!$A$9:$A$109"),
        ("xl/charts/chart2.xml", "' SIM'!$E$9:$E$109"),
    }


def test_preserve_layout_refresh_removes_acf31f4_unused_external_link(
    tmp_path: Path,
) -> None:
    from tools import master_journal_workbook as mjw

    path = _git_workbook_fixture("acf31f4", tmp_path)
    before_artifacts = _external_workbook_package_artifacts(path)
    assert before_artifacts["parts"] == [
        "xl/externalLinks/_rels/externalLink1.xml.rels",
        "xl/externalLinks/externalLink1.xml",
    ]
    assert before_artifacts["obsolete_targets"]
    assert mjw._external_workbook_formula_references(path) == []
    before = _canonical_preservation_signature(path)

    snapshot = read_master_journal_source(path)
    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
    )
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)

    _assert_opc_relationship_integrity(path)
    assert _external_workbook_package_artifacts(path) == {
        "parts": [],
        "external_references": [],
        "relationships": [],
        "content_types": [],
        "obsolete_targets": [],
    }
    assert mjw._external_workbook_formula_references(path) == []
    normalized = _canonical_preservation_signature(path)
    assert normalized["manual_overrides"] == before["manual_overrides"]

    second_snapshot = read_master_journal_source(path)
    second_result = update_master_journal_workbook_data_only(
        path,
        second_snapshot,
        preserve_existing_layout=True,
    )
    assert second_result["ok"] is True
    Path(second_result["candidate_path"]).replace(path)
    after = _canonical_preservation_signature(path)
    for key, expected in normalized.items():
        assert after[key] == expected, key


def test_external_dependency_guard_rejects_formula_name_and_chart(
    tmp_path: Path,
) -> None:
    from openpyxl.chart import LineChart, Reference
    from openpyxl.workbook.defined_name import DefinedName
    from tools import master_journal_workbook as mjw

    path = tmp_path / "external-dependency.xlsx"
    build_master_journal_workbook(sample_snapshot(), path)
    wb = load_workbook(path, data_only=False)
    stats = wb[STATS1_SHEET]
    stats["Z250"] = "='[External Formula.xlsx]Data'!$A$1"
    wb.defined_names.add(
        DefinedName(
            "ExternalName",
            attr_text="='[External Name.xlsx]Data'!$A$1",
        )
    )
    stats["Y250"] = 1
    stats["Y251"] = 2
    chart = LineChart()
    chart.add_data(
        Reference(stats, min_col=25, min_row=250, max_row=251)
    )
    chart.series[0].val.numRef.f = (
        "'[External Chart.xlsx]Data'!$A$1:$A$2"
    )
    stats.add_chart(chart, "Z252")
    wb.save(path)
    wb.close()

    references = mjw._external_workbook_formula_references(path)
    assert any(item.startswith("xl/worksheets/") for item in references)
    assert any(item.startswith("definedName:") for item in references)
    assert any(item.startswith("xl/charts/") for item in references)
    before_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(
        RuntimeError,
        match="genuine external workbook formula/name/chart references",
    ):
        update_master_journal_workbook_data_only(
            path,
            sample_snapshot(),
            preserve_existing_layout=True,
        )
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash
    assert not path.with_suffix(".update-candidate.tmp.xlsx").exists()


def test_data_only_update_repairs_stale_recommendation_columns_and_stats1_labels(tmp_path: Path):
    out = tmp_path / "stale_recommendations.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)

    wb = load_workbook(out)
    trade_log = wb["Trade Log"]
    current_header_map = _trade_log_header_map(trade_log)
    row_snapshots = []
    for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1):
        if not any(trade_log.cell(row, col).value not in (None, "") for col in current_header_map.values()):
            continue
        row_snapshots.append({
            header: trade_log.cell(row, col).value
            for header, col in current_header_map.items()
            if header in TRADE_LOG_HEADERS
        })

    for merged in list(trade_log.merged_cells.ranges):
        if merged.min_row <= 3 and merged.max_row >= 1:
            trade_log.unmerge_cells(str(merged))
    row1, row2, row3 = _trade_log_three_row_header_values_for(RECOMMENDATION_TRADE_LOG_HEADERS)
    for col in range(1, max(trade_log.max_column, len(RECOMMENDATION_TRADE_LOG_HEADERS)) + 1):
        for row in range(1, trade_log.max_row + 1):
            trade_log.cell(row, col).value = None
    for col, header in enumerate(RECOMMENDATION_TRADE_LOG_HEADERS, start=1):
        trade_log.cell(1, col).value = row1[col - 1]
        trade_log.cell(2, col).value = row2[col - 1]
        trade_log.cell(3, col).value = row3[col - 1]
        if header not in MOVE_TO_FIELD_MAP:
            trade_log.merge_cells(start_row=1, start_column=col, end_row=3, end_column=col)
        else:
            trade_log.merge_cells(start_row=2, start_column=col, end_row=3, end_column=col)
    for group_label, group_headers in (
        ("Move to Break-Even", list(MOVE_TO_FIELD_MAP)[:5]),
        ("Move to Profit", list(MOVE_TO_FIELD_MAP)[5:]),
    ):
        cols = [RECOMMENDATION_TRADE_LOG_HEADERS.index(header) + 1 for header in group_headers]
        trade_log.merge_cells(start_row=1, start_column=min(cols), end_row=1, end_column=max(cols))
        trade_log.cell(1, min(cols)).value = group_label
    for offset, snapshot in enumerate(row_snapshots):
        row = TRADE_LOG_DATA_START_ROW + offset
        for col, header in enumerate(RECOMMENDATION_TRADE_LOG_HEADERS, start=1):
            if header == STOP_RECOMMENDATION_HEADER:
                trade_log.cell(row, col).value = "Reduce stop loss"
            elif header == TARGET_RECOMMENDATION_HEADER:
                trade_log.cell(row, col).value = "Reduce target"
            else:
                trade_log.cell(row, col).value = snapshot.get(header)

    stats1 = wb[STATS1_SHEET]
    max_target_row = next(row for row in range(1, stats1.max_row + 1) if stats1.cell(row, 1).value == "Max target %")
    stats1.cell(max_target_row, 1).value = None
    stats1.cell(max_target_row + 1, 1).value = None
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)

    checked = load_workbook(out)
    try:
        trade_log = checked["Trade Log"]
        assert _trade_log_header_map(trade_log) == {header: col for col, header in enumerate(TRADE_LOG_HEADERS, start=1)}
        assert trade_log.max_column == len(TRADE_LOG_HEADERS)
        assert trade_log.cell(1, len(TRADE_LOG_HEADERS)).value == "Row ID"
        assert [
            trade_log.cell(1, col).value
            for col in range(1, trade_log.max_column + 1)
            if str(trade_log.cell(1, col).value or "").strip() == "Recommendation"
        ] == []

        stats1 = checked[STATS1_SHEET]
        first_winners_row = next(row for row in range(1, stats1.max_row + 1) if stats1.cell(row, 1).value == "Winners")
        max_target_row = next(
            row
            for row in range(1, first_winners_row)
            if stats1.cell(row, 1).value == "Max target %"
        )
        assert stats1.cell(max_target_row + 1, 1).value == "Recommendation"
        values = [stats1.cell(max_target_row + 1, col).value for col in range(2, 5)]
        assert all(
            value in (None, "") or "Recommended:" in str(value)
            for value in values
        )
    finally:
        checked.close()


def test_trade_log_row_heights_are_normalized_on_data_only_update(tmp_path: Path):
    path = tmp_path / "trade-log-row-heights.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    trade_log = wb["Trade Log"]
    trade_log.row_dimensions[TRADE_LOG_DATA_START_ROW].height = 45
    trade_log.row_dimensions[TRADE_LOG_DATA_START_ROW + 1].height = 30
    trade_log.row_dimensions[23].height = 60
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    checked = load_workbook(path)
    try:
        trade_log = checked["Trade Log"]
        assert trade_log.row_dimensions[TRADE_LOG_DATA_START_ROW].height == 15
        assert trade_log.row_dimensions[TRADE_LOG_DATA_START_ROW + 1].height == 15
        assert trade_log.row_dimensions[23].height == 15
    finally:
        checked.close()


def test_trade_log_new_schema_distances_and_header_aware_update(tmp_path: Path):
    out = tmp_path / "new_schema.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    assert _trade_log_header_map(ws) == {header: col for col, header in enumerate(TRADE_LOG_HEADERS, start=1)}
    stop_distance = ws.cell(_trade_data_row(), _header_col(ws, "Stop Loss Distance"))
    target_distance = ws.cell(_trade_data_row(), _header_col(ws, "Target Distance"))
    assert stop_distance.number_format == "0.00%"
    assert target_distance.number_format == "0.00%"
    assert stop_distance.value == pytest.approx(abs(1.09 - 1.1) / 1.1)
    assert target_distance.value == pytest.approx(abs(1.12 - 1.1) / 1.1)
    assert ws.cell(1, _header_col(ws, "Target Price")).value == "Target Price"
    assert ws.cell(1, _header_col(ws, "Commission")).value == "Commission"
    assert ws.cell(1, _header_col(ws, "Net P/L")).value == "Net P/L"
    assert ws.cell(1, _header_col(ws, "Profit %")).value == "Profit %"
    assert ws.cell(1, _header_col(ws, "Balance After")).value == "Balance After"
    wb.save(out); wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    updated = load_workbook(out)
    ws2 = updated["Trade Log"]
    assert _trade_log_header_map(ws2) == {header: col for col, header in enumerate(TRADE_LOG_HEADERS, start=1)}
    assert ws2.cell(_trade_data_row(), _header_col(ws2, "Commission")).value in (None, "")
    assert ws2.cell(_trade_data_row(), _header_col(ws2, "Net P/L")).value == 120.5
    assert ws2.cell(_trade_data_row(), _header_col(ws2, "Profit %")).value == pytest.approx(0.023)
    assert ws2.cell(_trade_data_row(), _header_col(ws2, "R-Multiple")).value == 1.2
    assert ws2.cell(_trade_data_row(), _header_col(ws2, "Balance After")).value == 1000
    updated.close()


def test_dashboard_market_risk_cells_and_grey_no_metric_cells(tmp_path: Path):
    from openpyxl import Workbook
    out = tmp_path / "dashboard_market.xlsx"
    wb = Workbook()
    dash = wb.active
    dash.title = "Dashboard"
    wb.create_sheet("Trade Log")
    wb.create_sheet("Instrument Averages")
    wb.create_sheet("P&L Calendar")
    dash["B1"] = "Overall"; dash["C1"] = "FX"; dash["D1"] = "Crypto"
    dash["A33"] = "Winners"; dash["A34"] = "Avg result %"; dash["A35"] = "Avg stop %"; dash["A36"] = "Avg target %"; dash["A37"] = "Avg R"
    dash["A38"] = "Losers"; dash["A39"] = "Avg result %"; dash["A40"] = "Avg stop %"; dash["A41"] = "Avg target %"; dash["A42"] = "Avg R"
    dash["A43"] = "Drawdown"; dash["A44"] = "Max drawdown"; dash["A45"] = "Avg drawdown"
    dash["F1"] = "Instrument leaders"; dash["J1"] = "Account Balances"
    dash["J2"] = "Account"; dash["K2"] = "Balance"; dash["L2"] = "Currency"
    dash["D35"].fill = PatternFill("solid", fgColor="EAF2F8")
    _ensure_trade_log_headers(wb)
    wb.save(out); wb.close()

    snap = {
        "items": [],
        "stats": {"totals": {}, "groups": {
            "by_market": {
                "overall": {"max_drawdown_pct": 9.0, "avg_drawdown_pct": 4.5},
                "fx": {"max_drawdown_pct": 10.0, "avg_drawdown_pct": 5.0},
                "crypto": {"max_drawdown_pct": 12.0, "avg_drawdown_pct": 6.0},
            },
            "leaders": {}, "duration": {},
            "risk_expectancy": {
                "avg_result_pct_winners": 1.0,
                "avg_stop_pct_winners": 1.1,
                "avg_target_pct_winners": 2.0,
                "avg_r_multiple_winners": 1.25,
                "avg_result_pct_losers": -3.0,
                "avg_stop_pct_losers": 3.0,
                "avg_target_pct_losers": 4.0,
                "avg_r_multiple_losers": -0.75,
                "max_drawdown_pct": 9.0,
                "avg_drawdown_pct": 4.5,
                "by_market": {
                    "overall": {"avg_result_pct_winners": 1.0, "avg_stop_pct_winners": 1.1, "avg_target_pct_winners": 2.0, "avg_r_multiple_winners": 1.25, "avg_result_pct_losers": -3.0, "avg_stop_pct_losers": 3.0, "avg_target_pct_losers": 4.0, "avg_r_multiple_losers": -0.75, "max_drawdown_pct": 9.0, "avg_drawdown_pct": 4.5},
                    "fx": {"avg_result_pct_winners": 1.5, "avg_stop_pct_winners": 1.5, "avg_target_pct_winners": 2.5, "avg_r_multiple_winners": 1.5, "avg_result_pct_losers": -3.5, "avg_stop_pct_losers": 3.5, "avg_target_pct_losers": 4.5, "avg_r_multiple_losers": -0.5, "max_drawdown_pct": 10.0, "avg_drawdown_pct": 5.0},
                    "crypto": {"avg_result_pct_winners": 5.5, "avg_stop_pct_winners": 5.5, "avg_target_pct_winners": 6.5, "avg_r_multiple_winners": 2.5, "avg_result_pct_losers": -7.5, "avg_stop_pct_losers": 7.5, "avg_target_pct_losers": 8.5, "avg_r_multiple_losers": -1.5, "max_drawdown_pct": 12.0, "avg_drawdown_pct": 6.0},
                },
            },
        }},
        "balances": [],
    }
    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    updated = load_workbook(out)
    d = updated[STATS1_SHEET]
    section_rows = {
        str(d.cell(row, 1).value or ""): row
        for row in range(1, d.max_row + 1)
        if str(d.cell(row, 1).value or "") in {"Winners", "Losers", "Drawdown"}
    }
    def row_in_section(section: str, label: str) -> int:
        start = section_rows[section] + 1
        end = min(
            [row for name, row in section_rows.items() if row > section_rows[section]] or [d.max_row + 1]
        )
        return next(
            row for row in range(start, end)
            if str(d.cell(row, 1).value or "").strip() == label
        )

    winners_pct = row_in_section("Winners", "Percentage expectancy")
    winners_stop = row_in_section("Winners", "Avg stop %")
    winners_r = row_in_section("Winners", "R expectancy")
    losers_pct = row_in_section("Losers", "Percentage expectancy")
    losers_r = row_in_section("Losers", "R expectancy")
    max_drawdown = row_in_section("Drawdown", "Max drawdown")
    avg_drawdown = row_in_section("Drawdown", "Avg drawdown")
    assert d.cell(winners_pct, 3).value == pytest.approx(0.015)
    assert d.cell(winners_pct, 4).value == pytest.approx(0.055)
    assert d.cell(winners_pct, 3).number_format == "0.00%"
    assert d.cell(winners_pct, 4).number_format == "0.00%"
    assert d.cell(winners_stop, 3).value == pytest.approx(0.015)
    assert d.cell(winners_stop, 4).value in (None, "")
    assert d.cell(winners_stop, 3).number_format == "0.00%"
    assert d.cell(winners_stop, 4).number_format == "0.00%"
    assert d.cell(winners_r, 3).value == pytest.approx(1.5)
    assert d.cell(winners_r, 4).value == pytest.approx(2.5)
    assert d.cell(winners_r, 3).number_format == '0.000"R"'
    assert d.cell(winners_r, 4).number_format == '0.000"R"'
    assert d.cell(losers_pct, 3).value == pytest.approx(-0.035)
    assert d.cell(losers_r, 4).number_format == '0.000"R"'
    assert d.cell(max_drawdown, 3).value == pytest.approx(0.10)
    assert d.cell(max_drawdown, 4).value == pytest.approx(0.12)
    assert d.cell(avg_drawdown, 3).value == pytest.approx(0.05)
    assert d.cell(avg_drawdown, 4).value == pytest.approx(0.06)
    assert d.cell(max_drawdown, 3).number_format == "0.00%"
    assert d.cell(avg_drawdown, 4).number_format == "0.00%"
    updated.close()


def _old_trade_log_headers():
    return list(OLD_TRADE_LOG_HEADERS)


def _minimal_old_schema_workbook(path: Path):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Dashboard"
    ws["A1"] = "Overall"; ws["D1"] = "FX"; ws["G1"] = "Crypto"; ws["J1"] = "Winners"; ws["J8"] = "Losers"; ws["J14"] = "Drawdown"; ws["M1"] = "Instrument leaders"; ws["P1"] = "Account Balances"
    ws["P2"] = "Account"; ws["Q2"] = "Balance"; ws["R2"] = "Currency"; ws["P3"] = "BINANCE"
    tl = wb.create_sheet("Trade Log")
    for c, h in enumerate(_old_trade_log_headers(), start=1):
        tl.cell(1, c, h)
    tl.append(["2026-01-01", "2026-01-01", "BINANCE", "BTCUSDT", "BUY", 1, 10, 11, "", "", "", "", "", 1, 0.01, 1, 101, "00:00:01:00", "No", "Old setup", "1H", "No", "Old notes", "", "", "USDT", "trade", "old-row"])
    tl.freeze_panes = "A2"
    tl.auto_filter.ref = "A1:AB2"
    inst = wb.create_sheet("Instrument Averages")
    inst.append(["Symbol", "Trades"])
    inst.freeze_panes = "A2"
    inst.auto_filter.ref = "A1:B1"
    wb.create_sheet("P&L Calendar")
    wb.save(path)
    wb.close()


def _validation_for_col(ws, col_letter: str):
    col_idx = coordinate_to_tuple(f"{col_letter}2")[1]
    out = []
    for dv in ws.data_validations.dataValidation:
        if any(rng.min_col <= col_idx <= rng.max_col for rng in dv.cells.ranges):
            out.append(dv)
    return out


def test_trade_log_quality_columns_insert_after_test(tmp_path: Path):
    p = tmp_path / "old_schema.xlsx"
    _minimal_old_schema_workbook(p)
    snap = {"items": [{"id": "old-row", "row_type": "trade", "account": "BINANCE", "symbol": "BTCUSDT", "side": "BUY", "open_time": "2026-01-01", "close_time": "2026-01-01", "net_profit": 1}], "stats": {"totals": {}, "groups": {"by_market": {}, "risk_expectancy": {}, "leaders": {}}}, "balances": [{"account_label": "BINANCE", "balance": 0, "currency": "USDT"}]}
    res = update_master_journal_workbook_data_only(p, snap)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(p)
    wb = load_workbook(p)
    assert wb.sheetnames[:len(SHEET_ORDER)] == [
        STATS1_SHEET,
        STATS2_SHEET,
        "Trade Log",
        SYMBOLS_SHEET,
        "P&L Calendar",
    ]
    assert "Dashboard" not in wb.sheetnames
    assert "Instrument Averages" not in wb.sheetnames
    ws = wb["Trade Log"]
    headers = list(_trade_log_header_map(ws))
    assert headers == TRADE_LOG_HEADERS
    wb.close()
    duration_col = _header_col(ws, "Trade Duration (DD:HH:MM:SS)")
    assert headers[duration_col:duration_col + 10] == list(MOVE_TO_FIELD_MAP)
    quality_start = _header_col(ws, "Test") - 1
    assert headers[quality_start:quality_start + 7] == [
        "Test", "Pattern", "EMA", "VWAP", "ATHS/ATLS", "Order", "Round Number",
    ]
    assert "Close" not in headers
    assert _header_col(ws, "Close Stopout") > _header_col(ws, "Pattern")
    row_id_letter = get_column_letter(_header_col(ws, "Row ID"))
    assert ws.cell(1, _header_col(ws, "Row ID")).value == "Row ID"
    assert ws.column_dimensions[row_id_letter].hidden is True
    assert ws.auto_filter.ref == f"A3:{get_column_letter(len(TRADE_LOG_HEADERS))}{ws.max_row}"

def test_trade_log_quality_dropdowns(tmp_path: Path):
    p = tmp_path / "quality_dropdowns.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    ws = load_workbook(p)["Trade Log"]
    def validations(header):
        return _validation_for_col(ws, get_column_letter(_header_col(ws, header)))
    assert any(dv.formula1 == '"Yes,No"' and dv.allow_blank for dv in validations("Test"))
    assert any(dv.formula1 == '"range,channel"' and dv.allow_blank for dv in validations("Pattern"))
    assert any(dv.formula1 == '"All-Time High,All-Time Low"' and dv.allow_blank for dv in validations("ATHS/ATLS"))
    assert any(dv.formula1 == '"Market,Limit"' and dv.allow_blank for dv in validations("Order"))
    for header in ["VWAP", "Round Number", "Spiked Out", "Close Stopout", "Near Perfect Entry", "Near Win", "Early Close"]:
        assert any(dv.formula1 == '"Yes,No"' and dv.allow_blank for dv in validations(header))
    assert validations("EMA") == []

def test_trade_log_quality_manual_values_survive_resync(tmp_path: Path):
    from datetime import datetime

    p = tmp_path / "quality_resync.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, p)
    wb = load_workbook(p)
    ws = wb["Trade Log"]
    vals = {
        "Trade Number": "C42",
        "Pattern": "legacy-manual",
        "EMA": "20/50",
        "VWAP": "Yes",
        "ATHS/ATLS": "All-Time High",
        "Order": "Limit",
        "Round Number": "Yes",
        "Spiked Out": "No",
        "Close Stopout": "No",
        "Near Perfect Entry": "Yes",
        "Near Win": "No",
        "Early Close": "Yes",
        "Move to Break Even Time": datetime(2026, 1, 1, 10, 0),
        "Move to Break Even Trigger Price": 123.45,
        "Move to Break Even Distance From Entry %": 0.0125,
        "Move to Profit Trigger Price": 125.0,
    }
    for header, value in vals.items():
        ws.cell(_trade_data_row(), _header_col(ws, header), value)
    row_id = ws.cell(_trade_data_row(), _header_col(ws, "Row ID")).value
    wb.save(p); wb.close()
    res = update_master_journal_workbook_data_only(p, snap)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(p)
    ws = load_workbook(p)["Trade Log"]
    rid_col = _header_col(ws, "Row ID")
    row_num = next(r for r in range(2, ws.max_row + 1) if ws.cell(r, rid_col).value == row_id)
    for header, value in vals.items():
        assert ws.cell(row_num, _header_col(ws, header)).value == value
    assert ws.cell(row_num, _header_col(ws, "Trade Number")).number_format == "@"
    assert ws.cell(row_num, _header_col(ws, "Move to Break Even Time")).number_format == "yyyy-mm-dd hh:mm:ss"
    assert ws.cell(row_num, _header_col(ws, "Move to Break Even Distance From Entry %")).number_format == "0.00%"


def test_read_master_journal_manual_overrides_reads_quality_columns(tmp_path: Path):
    p = tmp_path / "manual_quality.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    ws = wb["Trade Log"]
    ws.cell(_trade_data_row(), _header_col(ws, "Pattern"), "Pullback")
    ws.cell(_trade_data_row(), _header_col(ws, "EMA"), "9")
    ws.cell(_trade_data_row(), _header_col(ws, "VWAP"), "No")
    ws.cell(_trade_data_row(), _header_col(ws, "ATHS/ATLS"), "All-Time Low")
    rid = ws.cell(_trade_data_row(), _header_col(ws, "Row ID")).value
    wb.save(p); wb.close()
    ov = read_master_journal_manual_overrides(p)
    assert ov[rid]["pattern"] == "Pullback"
    assert ov[rid]["ema"] == "9"
    assert ov[rid]["vwap"] == "No"
    assert ov[rid]["aths_atls"] == "All-Time Low"


def test_move_to_time_fields_are_json_safe_in_source_and_manual_overrides(tmp_path: Path):
    path = tmp_path / "move_to_times.xlsx"
    build_master_journal_workbook(sample_snapshot(), path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    headers = _trade_log_header_map(ws)
    rows_by_id = {
        str(ws.cell(row, headers["Row ID"]).value or ""): row
        for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)
    }
    ws.cell(rows_by_id["t1"], headers["Move to Break Even Time"]).value = datetime(2026, 5, 1, 10, 1, 2)
    ws.cell(rows_by_id["t1"], headers["Move to Profit Time"]).value = "2026-05-01T11:02:03+10:00"
    ws.cell(rows_by_id["t2"], headers["Move to Break Even Time"]).value = None
    ws.cell(rows_by_id["t2"], headers["Move to Profit Time"]).value = date(2026, 5, 2)
    wb.save(path)
    wb.close()

    source = read_master_journal_source(path)
    source_by_id = {row["id"]: row for row in source["items"]}
    assert source_by_id["t1"]["move_to_break_even_time"] == "2026-05-01T10:01:02"
    assert source_by_id["t1"]["move_to_profit_time"] == "2026-05-01T11:02:03+10:00"
    assert source_by_id["t2"]["move_to_break_even_time"] == ""
    assert source_by_id["t2"]["move_to_profit_time"] == "2026-05-02T00:00:00"

    overrides = read_master_journal_manual_overrides(path)
    for row_id in ("t1", "t2"):
        assert overrides[row_id]["move_to_break_even_time"] == source_by_id[row_id]["move_to_break_even_time"]
        assert overrides[row_id]["move_to_profit_time"] == source_by_id[row_id]["move_to_profit_time"]
    json.dumps({"items": source["items"]})
    json.dumps(overrides)


def test_read_master_journal_source_reads_quality_columns(tmp_path: Path):
    p = tmp_path / "source_quality.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    ws = wb["Trade Log"]
    ws.cell(_trade_data_row(), _header_col(ws, "Pattern"), "Range")
    ws.cell(_trade_data_row(), _header_col(ws, "VWAP"), "Yes")
    ws.cell(_trade_data_row(), _header_col(ws, "Order"), "Market")
    ws.cell(_trade_data_row(), _header_col(ws, "Near Win"), "Yes")
    rid = ws.cell(_trade_data_row(), _header_col(ws, "Row ID")).value
    wb.save(p); wb.close()
    item = next(r for r in read_master_journal_source(p)["items"] if r["id"] == rid)
    assert item["pattern"] == "Range"
    assert item["vwap"] == "Yes"
    assert item["order_type"] == "Market"
    assert item["near_win"] == "Yes"


def test_checked_in_master_journal_read_is_json_safe_and_read_only() -> None:
    path = Path("journal") / "Trading Journal.xlsx"
    if not path.exists():
        pytest.skip("checked-in Trading Journal.xlsx is not available")
    before_hash = hashlib.sha256(path.read_bytes()).hexdigest()

    wb = load_workbook(path, data_only=True, read_only=True)
    try:
        trade_log = wb["Trade Log"]
        headers = _trade_log_header_map(trade_log)
        row_type_index = headers["Row Type"] - 1
        row_id_index = headers["Row ID"] - 1
        max_required_index = max(row_type_index, row_id_index)
        canonical_row_ids = []
        for values in trade_log.iter_rows(
            min_row=TRADE_LOG_DATA_START_ROW,
            max_col=max_required_index + 1,
            values_only=True,
        ):
            row_type = str(values[row_type_index] or "trade").strip().lower()
            row_id = str(values[row_id_index] or "").strip()
            if row_type in {"trade", "cashflow", "monthly_aud_reval"} and row_id:
                canonical_row_ids.append(row_id)
    finally:
        wb.close()

    payload = read_master_journal_source(path)

    def _find_non_json_dates(value):
        if isinstance(value, (date, datetime)):
            return [value]
        if isinstance(value, dict):
            return [item for child in value.values() for item in _find_non_json_dates(child)]
        if isinstance(value, (list, tuple)):
            return [item for child in value for item in _find_non_json_dates(child)]
        return []

    payload_row_ids = [str(item.get("id") or "").strip() for item in payload["items"]]
    assert len(canonical_row_ids) == len(set(canonical_row_ids))
    assert len(payload_row_ids) == len(canonical_row_ids)
    assert set(payload_row_ids) == set(canonical_row_ids)
    assert _find_non_json_dates(payload) == []
    json.dumps(payload)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash


def test_update_data_only_writes_dashboard_horizontal_core_metric_aliases(tmp_path: Path):
    from openpyxl import Workbook
    p = tmp_path / "horizontal.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "Dashboard"
    wb.create_sheet("Trade Log"); wb.create_sheet("Instrument Averages"); wb.create_sheet("P&L Calendar")
    ws["B1"] = "Overall"; ws["C1"] = "FX"; ws["D1"] = "Crypto"
    ws["A11"] = "Best Win Streak"; ws["A12"] = "Worst Losing Streak"; ws["A15"] = "Avg stop %"; ws["A16"] = "Min stop %"; ws["A17"] = "Max stop %"; ws["A18"] = "Avg target %"; ws["A19"] = "Min target %"; ws["A20"] = "Max target %"
    ws["F1"] = "Winners"; ws["F8"] = "Losers"; ws["F14"] = "Drawdown"; ws["I1"] = "Instrument leaders"; ws["L1"] = "Account Balances"; ws["L2"] = "Account"; ws["M2"] = "Balance"; ws["N2"] = "Currency"; ws["L3"] = "BINANCE"
    _ensure_trade_log_headers(wb)
    for row in range(TRADE_LOG_DATA_START_ROW, TRADE_LOG_DATA_START_ROW + 2):
        wb["Trade Log"].row_dimensions[row].height = 15
    wb.save(p); wb.close()
    snap = {"stats": {"totals": {}, "groups": {"by_market": {"overall": {"winning_streak": 4, "losing_streak": 3, "max_stop_pct": 8.5, "max_target_pct": 9.5, STOP_RECOMMENDATION_HEADER: "Reduce stop loss", TARGET_RECOMMENDATION_HEADER: "Increase target — Recommended: 3.0R"}, "fx": {"winning_streak": 2, "losing_streak": 1, "max_stop_pct": 4.0, "max_target_pct": 5.0, STOP_RECOMMENDATION_HEADER: "Keep stop loss", TARGET_RECOMMENDATION_HEADER: "Keep target — Recommended: 2.5R"}, "crypto": {"winning_streak": 6, "losing_streak": 7, "max_stop_pct": 10.75, "max_target_pct": 12.25, STOP_RECOMMENDATION_HEADER: "Increase stop loss", TARGET_RECOMMENDATION_HEADER: "Reduce target — Recommended: 2.0R"}}, "risk_expectancy": {}, "leaders": {}, "duration": {}}}, "balances": [{"account_label": "BINANCE", "balance": 0, "currency": "USDT"}]}
    res = update_master_journal_workbook_data_only(p, snap)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(p)
    ws = load_workbook(p)[STATS1_SHEET]
    assert [ws.cell(11, c).value for c in range(2, 5)] == [4, 2, 6]
    assert [ws.cell(14, c).value for c in range(2, 5)] == [3, 1, 7]
    max_target_row = next(row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "Max target %")
    assert [ws.cell(max_target_row, c).value for c in range(2, 5)] == [pytest.approx(0.095), pytest.approx(0.05), pytest.approx(0.1225)]
    assert [ws.cell(max_target_row, c).number_format for c in range(2, 5)] == ["0.00%", "0.00%", "0.00%"]
    max_stop_row = next(row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "Max stop %")
    stop_recommendation_row = max_stop_row + 1
    target_recommendation_row = max_target_row + 1
    assert ws.cell(stop_recommendation_row, 1).value == "Recommendation"
    assert [ws.cell(stop_recommendation_row, c).value for c in range(2, 5)] == [None, None, None]
    assert ws.cell(target_recommendation_row, 1).value == "Recommendation"
    assert [ws.cell(target_recommendation_row, c).value for c in range(2, 5)] == [None, None, None]
    assert all(str(ws.cell(row, 1).value or "").strip() != "Source" for row in range(1, ws.max_row + 1))
    assert all(_cell_fill_rgb(ws.cell(11, col)) == "C6EFCE" for col in range(2, 5))
    assert all(_cell_font_rgb(ws.cell(11, col)) == "006100" for col in range(2, 5))
    assert all(_cell_fill_rgb(ws.cell(14, col)) == "FFC7CE" for col in range(2, 5))
    assert all(_cell_font_rgb(ws.cell(14, col)) == "9C0006" for col in range(2, 5))


def test_stats1_manual_a_column_merges_survive_data_only_update(tmp_path: Path):
    path = tmp_path / "manual-merge.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    stats1.merge_cells("A52:A53")
    stats1["A52"] = "Manual merged note"
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        assert "A52:A53" in {str(rng) for rng in out[STATS1_SHEET].merged_cells.ranges}
        assert out[STATS1_SHEET]["A52"].value == "Manual merged note"
    finally:
        out.close()


def test_stats1_manual_merges_prevent_optional_winners_row_insertion(tmp_path: Path):
    path = tmp_path / "manual-merge-missing-optional.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    winners_row = next(row for row in range(1, stats1.max_row + 1) if stats1.cell(row, 1).value == "Winners")
    stats1.cell(winners_row + 1, 1).value = "Avg stop %"
    stats1.merge_cells("A52:A53")
    stats1["A52"] = "Manual merged note"
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snap)
    assert result["ok"] is True
    assert "Winners: Min stop %" in result["diagnostics"].get("skipped_dashboard_metric_rows_due_to_manual_merges", [])
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        ws = out[STATS1_SHEET]
        assert "A52:A53" in {str(rng) for rng in ws.merged_cells.ranges}
        assert ws["A52"].value == "Manual merged note"
    finally:
        out.close()


def test_legacy_stats1_metric_source_merges_are_cleaned_without_touching_manual_notes(tmp_path: Path):
    path = tmp_path / "merged-source-pairs.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    rows = defaultdict(list)
    for row in range(1, stats1.max_row + 1):
        rows[str(stats1.cell(row, 1).value or "")].append(row)
    source_metric_row = rows["Min stop %"][0]
    stats1.insert_rows(source_metric_row + 1, 1)
    stats1.merge_cells(start_row=source_metric_row, start_column=1, end_row=source_metric_row + 1, end_column=1)
    stats1.cell(source_metric_row, 1).value = "Min stop %"
    stats1.cell(source_metric_row + 1, 2).value = "Source"
    stats1.cell(source_metric_row + 1, 3).value = "EURUSD source detail"
    stats1.merge_cells("A200:A201")
    stats1["A200"] = "Manual merged note"
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        ws = out[STATS1_SHEET]
        merged_ranges = {str(rng) for rng in ws.merged_cells.ranges}
        assert f"A{source_metric_row}:A{source_metric_row + 1}" not in merged_ranges
        assert all(
            str(ws.cell(row, col).value or "").strip() != "Source"
            for row in range(1, ws.max_row + 1)
            for col in range(1, ws.max_column + 1)
        )
        metric_row = next(row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "Min stop %")
        assert "EURUSD" in str(ws.cell(metric_row, 2).value)
        manual_cell = next(cell for row in ws.iter_rows() for cell in row if cell.value == "Manual merged note")
        assert any(rng.min_row <= manual_cell.row <= rng.max_row and rng.min_col == 1 for rng in ws.merged_cells.ranges)
    finally:
        out.close()


def test_drawdown_detail_rows_are_split_for_stats1_and_reports(tmp_path: Path):
    snap = sample_snapshot()
    snap["items"].append({
        "id": "drawdown-detail-balance-point",
        "row_type": "trade",
        "account": "OANDA DEMO",
        "asset_class": "fx",
        "symbol": "EURUSD",
        "side": "SELL",
        "open_time": "2026-05-02T01:00:00Z",
        "close_time": "2026-05-02T02:00:00Z",
        "net_profit": -20.0,
        "result_pct": -0.2,
        "r_multiple": -0.2,
        "analysis_balance_after_trade": 980.0,
        "trade_duration_seconds": 3600,
    })
    detail = {"start_time": "2026-05-01T01:00:00Z", "end_time": "2026-05-02T02:00:00Z"}
    by_market = snap["stats"]["groups"]["by_market"]
    for market in ("overall", "fx", "crypto"):
        by_market.setdefault(market, {}).update({
            "min_drawdown_pct": 0.75,
            "avg_drawdown_pct": 1.0,
            "max_drawdown_pct": 1.25,
            "min_drawdown_detail": detail,
            "max_drawdown_detail": detail,
        })
    path = tmp_path / "drawdown-detail.xlsx"
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    try:
        for sheet_name, header in ((STATS1_SHEET, "Overall"), (REPORT_YEARLY_SHEET, 2026), ("2026", "May")):
            ws = wb[sheet_name]
            col = 2 if sheet_name == STATS1_SHEET else next(c for c in range(2, ws.max_column + 1) if ws.cell(1, c).value == header)
            rows = defaultdict(list)
            for row in range(1, ws.max_row + 1):
                rows[str(ws.cell(row, 1).value or "")].append(row)
            for label in ("Min drawdown", "Max drawdown"):
                row = rows[label][0]
                assert ws.cell(row, col).number_format == "0.00%"
                assert isinstance(ws.cell(row, col).value, (int, float))
                assert ws.cell(row + 1, 1).value == "Start"
                assert ws.cell(row + 2, 1).value == "End"
                assert str(ws.cell(row + 1, col).value).startswith("2026-05-")
                assert str(ws.cell(row + 2, col).value).startswith("2026-05-")
    finally:
        wb.close()


def test_data_only_update_splits_existing_inline_drawdown_detail(tmp_path: Path):
    path = tmp_path / "inline-drawdown.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    rows = {str(stats1.cell(row, 1).value or ""): row for row in range(1, stats1.max_row + 1)}
    min_row = rows["Min drawdown"]
    stats1.cell(min_row, 2).value = "0.00861227% (2020-04-12 16:42:00 to 2020-04-13 19:21:00)"
    stats1.cell(min_row + 1, 2).value = None
    stats1.cell(min_row + 2, 2).value = None
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        ws = out[STATS1_SHEET]
        min_row = next(row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "Min drawdown")
        assert ws.cell(min_row, 2).value == pytest.approx(0.0000861227)
        assert ws.cell(min_row, 2).number_format == "0.00%"
        assert ws.cell(min_row + 1, 1).value == "Start"
        assert ws.cell(min_row + 1, 2).value == "2020-04-12 16:42:00"
        assert ws.cell(min_row + 2, 1).value == "End"
        assert ws.cell(min_row + 2, 2).value == "2020-04-13 19:21:00"
    finally:
        out.close()


def test_stats2_net_pl_percentage_update_resets_stale_borders(tmp_path: Path):
    path = tmp_path / "stats2-net-pl.xlsx"
    snap = sample_snapshot()
    snap["balances"].append({"account_label": "OANDA DEMO", "balance": 980.0, "currency": "AUD"})
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    stats2 = wb[STATS2_SHEET]
    # Recreate the obsolete six-column layout so refresh must migrate the
    # As Of column away and retain Net P/L Percentage in canonical column E.
    stats2.insert_cols(5, 1)
    stats2.cell(2, 5).value = "As Of"
    headers = {str(stats2.cell(2, col).value or ""): col for col in range(1, stats2.max_column + 1)}
    net_col = headers["Net P/L Percentage"]
    account_col = headers["Account"]
    row = next(r for r in range(3, stats2.max_row + 1) if stats2.cell(r, account_col).value == "OANDA DEMO")
    stats2.cell(row, headers["As Of"]).value = "2026-05-31T00:00:00Z"
    custom_border = Border(left=Side(style="thick", color="FF123456"), right=Side(style="double", color="FF654321"))
    stats2.cell(row, net_col).border = custom_border
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        ws = out[STATS2_SHEET]
        final_headers = [str(ws.cell(2, col).value or "") for col in range(1, ws.max_column + 1)]
        assert sum(header.casefold() == "risk of ruin" for header in final_headers) == 1
        assert all(header.casefold() != "as of" for header in final_headers)
        assert final_headers[4] == "Net P/L Percentage"
        assert final_headers[5] == ""
        cell = ws.cell(row, 5)
        assert cell.value == pytest.approx(0.023)
        assert cell.number_format == "0.00%"
        assert _cell_fill_rgb(cell) == ""
        assert _cell_font_rgb(cell) == "000000"
        assert cell.border.left.style == "thin"
        assert cell.border.right.style == "medium"
    finally:
        out.close()


def test_report_period_rows_populate_core_counts_duration_and_drawdown(tmp_path: Path):
    snap = sample_snapshot()
    snap["period_reports"] = {}
    snap["items"].append({
        "id": "drawdown-row", "row_type": "trade", "account": "OANDA DEMO", "symbol": "EURUSD",
        "asset_class": "fx", "side": "SELL", "open_time": "2026-05-03T00:00:00Z",
        "close_time": "2026-05-03T00:02:00Z", "result_pct": -0.2,
        "net_profit": -20.0, "trade_duration_seconds": 7215,
        "analysis_balance_after_trade": 980.0,
    })
    snap["items"].append({
        "id": "test-row", "row_type": "trade", "account": "OANDA DEMO", "symbol": "AUDUSD",
        "asset_class": "fx", "side": "BUY", "open_time": "2026-05-04T00:00:00Z",
        "close_time": "2026-05-04T00:01:00Z", "result_pct": 99.0,
        "net_profit": 99.0, "trade_duration_seconds": 60, "is_test_trade": True,
    })
    path = tmp_path / "period-fallback.xlsx"
    build_master_journal_workbook(snap, path)
    wb = load_workbook(path)
    try:
        for sheet_name, header in ((REPORT_YEARLY_SHEET, 2026), ("2026", "May")):
            ws = wb[sheet_name]
            rows = {str(ws.cell(row, 1).value or ""): row for row in range(1, ws.max_row + 1)}
            col = next(c for c in range(2, ws.max_column + 1) if ws.cell(1, c).value == header)
            assert ws.cell(rows["Trades"], col).value == 3
            assert ws.cell(rows["Wins"], col).value == 1
            assert ws.cell(rows["Losses"], col).value == 2
            assert ws.cell(rows["Break-even"], col).value == 0
            assert ws.cell(rows["Test"], col).value == 1
            assert ws.cell(rows["Win rate"], col).value == pytest.approx(1 / 3)
            assert _parse_duration_text(ws.cell(rows["Shortest (DD:HH:MM:SS)"], col).value) is not None
            assert _parse_duration_text(ws.cell(rows["Winners min duration"], col).value) == 3700
            assert _parse_duration_text(ws.cell(rows["Winners avg duration"], col).value) == 3700
            assert _parse_duration_text(ws.cell(rows["Winners max duration"], col).value) == 3700
            assert _parse_duration_text(ws.cell(rows["Losers min duration"], col).value) == 7215
            assert _parse_duration_text(ws.cell(rows["Losers avg duration"], col).value) == 7215
            assert _parse_duration_text(ws.cell(rows["Losers max duration"], col).value) == 7215
            assert ws.cell(rows["Max drawdown"], col).value not in (None, "")
            assert ws.cell(rows["Max drawdown"] + 1, 1).value == "Start"
            assert ws.cell(rows["Max drawdown"] + 1, col).value not in (None, "")
            assert ws.cell(rows["Max drawdown"] + 2, 1).value == "End"
            assert ws.cell(rows["Max drawdown"] + 2, col).value not in (None, "")
    finally:
        wb.close()


def test_report_periods_exclude_test_only_aggregates_and_clear_stale_extrema(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    durations = [
        38,
        (8 * 24 * 60 * 60) + (7 * 60 * 60) + (57 * 60) + 16,
        *[300 + (index * 61) for index in range(12)],
    ]
    items = []
    for index, duration in enumerate(durations, start=1):
        winner = index % 2 == 1
        items.append(
            {
                "id": f"real-shaped-2026-test-{index:02d}",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "asset_class": "fx",
                "symbol": "EURUSD" if winner else "AUDUSD",
                "side": "BUY" if winner else "SELL",
                "open_time": f"2026-01-{index:02d}T00:00:00Z",
                "close_time": f"2026-01-{index:02d}T01:00:00Z",
                "entry_price": 1.1,
                "exit_price": 1.11 if winner else 1.09,
                "stop_loss": 1.09 if winner else 1.11,
                "take_profit": 1.12 if winner else 1.08,
                "net_profit": 10.0 if winner else -7.0,
                "result_pct": 1.25 if winner else -0.75,
                "r_multiple": 1.5 if winner else -1.0,
                "trade_duration_seconds": duration,
                "move_to_break_even_duration": max(0, duration // 3),
                "move_to_profit_duration": max(0, duration // 2),
                "analysis_balance_after_trade": 1000.0 + index,
                "is_test_trade": False,
            }
        )
    snapshot = {
        "items": items,
        "stats": {"totals": {}, "groups": {}},
        "balances": [],
    }
    path = tmp_path / "test-only-report-contract.xlsx"
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )

    source_suffix = re.compile(r" - [A-Z0-9/]+ 2026-\d{2}-\d{2}$")
    inline_specs = [
        (row, label, key)
        for row, (label, key, _kind, _semantic) in enumerate(
            mjw._REPORT_SPECS,
            start=2,
        )
        if key in mjw.INLINE_SOURCE_METRIC_KEYS
    ]
    initial = load_workbook(path, data_only=True)
    try:
        populated_inline = 0
        for sheet_name, header in (
            (REPORT_YEARLY_SHEET, 2026),
            ("2026", "January"),
        ):
            ws = initial[sheet_name]
            col = next(
                column
                for column in range(2, ws.max_column + 1)
                if ws.cell(1, column).value == header
            )
            for row, label, _key in inline_specs:
                assert ws.cell(row, 1).value == label
                value = ws.cell(row, col).value
                if value in (None, ""):
                    continue
                populated_inline += 1
                assert source_suffix.search(str(value)), (
                    sheet_name,
                    ws.cell(row, col).coordinate,
                    value,
                )
        assert populated_inline > 0
    finally:
        initial.close()

    for row in snapshot["items"]:
        row["is_test_trade"] = True
    fallback = mjw._report_bucket_from_period_rows(snapshot["items"])
    assert fallback["trades"] == 0
    assert fallback["wins"] == 0
    assert fallback["losses"] == 0
    assert fallback["test_trades"] == 14
    assert fallback.get("shortest_duration_seconds") is None
    assert fallback.get("longest_duration_seconds") is None
    assert not fallback.get("metric_sources")

    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert result["ok"] is True
    updated = load_workbook(Path(result["candidate_path"]), data_only=True)
    try:
        for sheet_name, header in (
            (REPORT_YEARLY_SHEET, 2026),
            ("2026", "January"),
        ):
            ws = updated[sheet_name]
            col = next(
                column
                for column in range(2, ws.max_column + 1)
                if ws.cell(1, column).value == header
            )
            label_rows = defaultdict(list)
            for row in range(2, ws.max_row + 1):
                label_rows[str(ws.cell(row, 1).value or "")].append(row)
            assert ws.cell(label_rows["Trades"][0], col).value == 0
            assert ws.cell(label_rows["Wins"][0], col).value == 0
            assert ws.cell(label_rows["Losses"][0], col).value == 0
            assert ws.cell(label_rows["Break-even"][0], col).value == 0
            assert ws.cell(label_rows["Test"][0], col).value == 14
            for row, label, _key in inline_specs:
                assert ws.cell(row, 1).value == label
                assert ws.cell(row, col).value in (None, ""), (
                    sheet_name,
                    ws.cell(row, col).coordinate,
                    ws.cell(row, col).value,
                )
            for label in (
                "Win rate",
                "Net P/L",
                "Gross percent gain",
                "Gross percent loss",
                "Gross IR gain",
                "Gross IR loss",
                "Percentage expectancy",
                "R expectancy",
                "Avg duration (DD:HH:MM:SS)",
            ):
                assert all(
                    ws.cell(row, col).value in (None, "")
                    for row in label_rows[label]
                ), (sheet_name, label)
    finally:
        updated.close()


def test_data_only_update_expands_trade_log_filter_through_trade_and_cashflow_tail(
    tmp_path: Path,
):
    path = tmp_path / "trade-log-filter-tail.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    original = load_workbook(path)
    try:
        original_filter = original["Trade Log"].auto_filter.ref
    finally:
        original.close()

    snapshot["items"].extend(
        [
            {
                "id": "filter-tail-trade",
                "row_type": "trade",
                "account": "OANDA DEMO",
                "asset_class": "fx",
                "symbol": "NZDUSD",
                "side": "BUY",
                "open_time": "2026-05-03T00:00:00Z",
                "close_time": "2026-05-03T01:00:00Z",
                "net_profit": 3.0,
                "result_pct": 0.3,
            },
            {
                "id": "filter-tail-cashflow",
                "row_type": "cashflow",
                "account": "OANDA DEMO",
                "symbol": "CASHFLOW",
                "side": "DEPOSIT",
                "open_time": "2026-05-04T00:00:00Z",
                "close_time": "2026-05-04T00:00:00Z",
                "cashflow_amount": 100.0,
                "cashflow_new_balance": 1100.0,
                "currency": "AUD",
            },
        ]
    )
    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert result["ok"] is True
    assert result["diagnostics"]["repaired_trade_log_auto_filter_layout"] is True

    updated = load_workbook(Path(result["candidate_path"]), data_only=True)
    try:
        ws = updated["Trade Log"]
        headers = _trade_log_header_map(ws)
        row_id_col = headers["Row ID"]
        row_by_id = {
            str(ws.cell(row, row_id_col).value or ""): row
            for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)
        }
        assert row_by_id["filter-tail-cashflow"] > row_by_id["filter-tail-trade"]
        min_col, min_row, max_col, max_row = range_boundaries(ws.auto_filter.ref)
        true_last_row = max(row_by_id.values())
        assert original_filter != ws.auto_filter.ref
        assert min_col == 1
        assert min_row == TRADE_LOG_FILTER_HEADER_ROW
        assert max_col == len(TRADE_LOG_HEADERS)
        assert max_row == true_last_row
        assert max_row >= row_by_id["filter-tail-cashflow"]
    finally:
        updated.close()


def test_update_data_only_repairs_unknown_currency_formats_after_schema_migration(monkeypatch, tmp_path: Path):
    from tools import master_journal_workbook as mjw

    p = tmp_path / "old_schema_unknown_currency.xlsx"
    _minimal_old_schema_workbook(p)
    snap = {
        "items": [{
            "id": "old-row",
            "row_type": "trade",
            "account": "OANDA DEMO",
            "symbol": "EURUSD",
            "side": "BUY",
            "open_time": "2026-01-01",
            "close_time": "2026-01-01",
            "commission": 1.25,
            "net_profit": 10.0,
            "result_pct": 1.0,
        }],
        "stats": {"totals": {}, "groups": {"by_market": {}, "risk_expectancy": {}, "leaders": {}}},
        "balances": [{"account_label": "BINANCE", "balance": 0, "currency": "USDT"}],
    }
    real_build = mjw.build_master_journal_workbook

    def build_with_unknown_formats(snapshot, output_path, **kwargs):
        result = real_build(snapshot, output_path, **kwargs)
        wb = load_workbook(output_path)
        ws = wb["Trade Log"]
        ws.cell(_trade_data_row(), _header_col(ws, "Commission")).number_format = '#,##0.00 "UNKNOWN"'
        ws.cell(_trade_data_row(), _header_col(ws, "Net P/L")).number_format = '#,##0.00 "UNKNOWN"'
        wb.save(output_path)
        wb.close()
        return result

    monkeypatch.setattr(mjw, "build_master_journal_workbook", build_with_unknown_formats)
    res = mjw.update_master_journal_workbook_data_only(p, snap)
    assert res["ok"] is True
    Path(res["candidate_path"]).replace(p)
    ws = load_workbook(p)["Trade Log"]
    assert ws.cell(1, _header_col(ws, "Commission")).value == "Commission"
    assert ws.cell(1, _header_col(ws, "Net P/L")).value == "Net P/L"
    commission_format = str(ws.cell(_trade_data_row(), _header_col(ws, "Commission")).number_format or "")
    net_pl_format = str(ws.cell(_trade_data_row(), _header_col(ws, "Net P/L")).number_format or "")
    assert "UNKNOWN" not in commission_format
    assert "UNKNOWN" not in net_pl_format
    assert "AUD" in commission_format
    assert "AUD" in net_pl_format


def _cf_rule_details(ws):
    details = []
    for key, rules in ws.conditional_formatting._cf_rules.items():
        sqref = str(key.sqref)
        for rule in rules:
            formula = getattr(rule, "formula", None) or []
            dxf = getattr(rule, "dxf", None)
            fill = getattr(getattr(dxf, "fill", None), "fgColor", None)
            details.append((sqref, [str(f) for f in formula], (str(getattr(fill, "rgb", "") or "")[-6:].upper() if fill else "")))
    return details


def _test_worksheet_part_name(package: zipfile.ZipFile, sheet_name: str) -> str:
    workbook_root = ET.fromstring(package.read("xl/workbook.xml"))
    relationship_id = next(
        str(
            sheet.attrib.get(
                f"{{{_OFFICE_RELATIONSHIP_NAMESPACE}}}id"
            )
            or ""
        )
        for sheet in workbook_root.findall(
            f".//{{{_SPREADSHEETML_NAMESPACE}}}sheet"
        )
        if str(sheet.attrib.get("name") or "") == sheet_name
    )
    relationships_root = ET.fromstring(
        package.read("xl/_rels/workbook.xml.rels")
    )
    target = next(
        str(relationship.attrib.get("Target") or "")
        for relationship in relationships_root.findall(
            f"{{{_PACKAGE_RELATIONSHIP_NAMESPACE}}}Relationship"
        )
        if str(relationship.attrib.get("Id") or "") == relationship_id
    )
    return (
        target.lstrip("/")
        if target.startswith("/")
        else posixpath.normpath(posixpath.join("xl", target))
    )


def _seed_formula_cached_value(
    path: Path,
    sheet_name: str,
    coordinate: str,
    cached_value: object,
) -> None:
    with zipfile.ZipFile(path, "r") as source_package:
        part_name = _test_worksheet_part_name(source_package, sheet_name)
        infos_and_payloads = [
            (info, source_package.read(info.filename))
            for info in source_package.infolist()
        ]
        package_comment = source_package.comment
    worksheet_payload = next(
        payload
        for info, payload in infos_and_payloads
        if info.filename == part_name
    )
    worksheet_root = ET.fromstring(worksheet_payload)
    cell = next(
        item
        for item in worksheet_root.findall(
            f".//{{{_SPREADSHEETML_NAMESPACE}}}c"
        )
        if str(item.attrib.get("r") or "") == coordinate
    )
    assert cell.find(f"{{{_SPREADSHEETML_NAMESPACE}}}f") is not None
    cached = cell.find(f"{{{_SPREADSHEETML_NAMESPACE}}}v")
    if cached is None:
        cached = ET.SubElement(cell, f"{{{_SPREADSHEETML_NAMESPACE}}}v")
    if isinstance(cached_value, bool):
        cell.set("t", "b")
        cached.text = "1" if cached_value else "0"
    elif isinstance(cached_value, str):
        cell.set("t", "str")
        cached.text = cached_value
    else:
        cell.attrib.pop("t", None)
        cached.text = str(cached_value)
    replacement = ET.tostring(
        worksheet_root,
        encoding="utf-8",
        xml_declaration=True,
    )
    rewritten = path.with_name(f".{path.name}.seed-cache.tmp")
    with zipfile.ZipFile(rewritten, "w") as target_package:
        target_package.comment = package_comment
        for info, payload in infos_and_payloads:
            target_package.writestr(
                info,
                replacement if info.filename == part_name else payload,
            )
    rewritten.replace(path)


def _install_trade_log_formula_cache(
    path: Path,
    row_id: str,
    header: str,
    formula: str,
    cached_value: object,
) -> str:
    wb = load_workbook(path, data_only=False)
    ws = wb["Trade Log"]
    row = _trade_log_row_by_id(ws, row_id)
    coordinate = ws.cell(row, _header_col(ws, header)).coordinate
    ws[coordinate] = formula
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(
        path,
        "Trade Log",
        coordinate,
        cached_value,
    )
    return coordinate


def _install_trade_log_array_formula_cache(
    path: Path,
    row_id: str,
    header: str,
    formula: str,
    cached_value: object,
) -> str:
    wb = load_workbook(path, data_only=False)
    ws = wb["Trade Log"]
    row = _trade_log_row_by_id(ws, row_id)
    coordinate = ws.cell(row, _header_col(ws, header)).coordinate
    ws[coordinate] = ArrayFormula(ref=coordinate, text=formula)
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(
        path,
        "Trade Log",
        coordinate,
        cached_value,
    )
    return coordinate


def test_trade_log_win_loss_row_conditional_formatting_uses_current_schema(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    ws = load_workbook(out)["Trade Log"]
    row_type_letter = get_column_letter(_header_col(ws, "Row Type"))
    net_pl_letter = get_column_letter(_header_col(ws, "Net P/L"))
    expected_range = f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}{ws.max_row}"
    row_rules = [d for d in _cf_rule_details(ws) if d[0] == expected_range]
    formulas = {tuple(d[1]) for d in row_rules}
    assert (f'AND(${row_type_letter}4="trade",${net_pl_letter}4>0)',) in formulas
    assert (f'AND(${row_type_letter}4="trade",${net_pl_letter}4<0)',) in formulas
    assert expected_range == f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}5"
    all_rule_text = " ".join(" ".join(formulas) for _range, formulas, _fill in _cf_rule_details(ws))
    assert "$AA" not in all_rule_text
    assert "A2:AB" not in " ".join(_cf_ranges(ws))


def test_trade_log_stale_conditional_formatting_removed_on_update(tmp_path: Path):
    from openpyxl.formatting.rule import FormulaRule

    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    ws.conditional_formatting.add(
        "A2:AB99",
        FormulaRule(formula=['AND($AA2="trade",$N2<0)'], fill=PatternFill("solid", fgColor="FFC7CE")),
    )
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, sample_snapshot())
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    ws = load_workbook(out)["Trade Log"]
    all_ranges = " ".join(_cf_ranges(ws))
    all_formulas = " ".join(" ".join(formula) for _range, formula, _fill in _cf_rule_details(ws))
    assert "A2:AB" not in all_ranges
    assert "$AA" not in all_formulas
    assert f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}5" in all_ranges


def test_conditional_formatting_uses_worksheet_api_not_unbound_class_method():
    src = Path("tools/master_journal_workbook.py").read_text(encoding="utf-8")
    test_src = Path("tests/test_master_journal_workbook.py").read_text(encoding="utf-8")
    forbidden = "ConditionalFormattingList" + ".add"
    assert forbidden not in src
    assert forbidden not in test_src
    assert "max_priority" not in src


def test_dashboard_trade_log_and_pnl_calendar_loss_profit_fills_match(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snapshot = sample_snapshot()
    snapshot["items"][1]["close_time"] = "2026-06-02T02:00:00Z"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    dash = wb[STATS1_SHEET]
    trade = wb["Trade Log"]
    cal = wb["P&L Calendar"]

    dashboard_fills = {
        _cell_fill_rgb(dash.cell(row, col))
        for row in range(1, dash.max_row + 1)
        for col in range(1, dash.max_column + 1)
    }
    assert "FFC7CE" in dashboard_fills
    assert "C6EFCE" in dashboard_fills

    expected_trade_range = f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}5"
    trade_row_rules = [d for d in _cf_rule_details(trade) if d[0] == expected_trade_range]
    trade_fills = {fill for _range, _formula, fill in trade_row_rules}
    assert trade_fills == {"FFC7CE", "C6EFCE"}

    assert _cf_rule_details(cal) == []
    assert _cell_fill_rgb(_calendar_month_cell(cal, 2026, "May")) == "C6EFCE"
    assert _cell_fill_rgb(_calendar_month_cell(cal, 2026, "June")) == "FFC7CE"


def test_pnl_calendar_update_removes_duplicate_generated_profit_loss_rules(tmp_path: Path):
    from openpyxl.formatting.rule import CellIsRule

    p = tmp_path / "calendar_stale_cf.xlsx"
    build_master_journal_workbook(sample_snapshot(), p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    cal.conditional_formatting.add(
        "B2:M2",
        CellIsRule(operator="greaterThan", formula=["0"], fill=PatternFill("solid", fgColor="FFFF00")),
    )
    cal.conditional_formatting.add(
        "B2:M2",
        CellIsRule(operator="lessThan", formula=["0"], fill=PatternFill("solid", fgColor="0000FF")),
    )
    wb.save(p)
    wb.close()

    snap = sample_snapshot()
    result = update_master_journal_workbook_data_only(p, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    details = [d for d in _cf_rule_details(cal) if d[0] == "B2:M2"]
    assert details == []
    assert "FFFF00" not in {fill for _range, _formula, fill in _cf_rule_details(cal)}
    assert "0000FF" not in {fill for _range, _formula, fill in _cf_rule_details(cal)}
    may = _calendar_month_cell(cal, 2026, "May")
    assert may.value == "1.20%, +0.40R, 2 trades"
    assert _cell_fill_rgb(may) == "C6EFCE"
    assert f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}5" in " ".join(_cf_ranges(wb["Trade Log"]))


def test_generated_pnl_calendar_update_removes_stale_profit_loss_rules(tmp_path: Path):
    from openpyxl.formatting.rule import CellIsRule

    p = tmp_path / "generated_calendar_stale_cf.xlsx"
    snapshot = sample_snapshot()
    snapshot["items"][1]["close_time"] = "2026-06-02T02:00:00Z"
    build_master_journal_workbook(snapshot, p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    cal.conditional_formatting.add(
        "B3:M3",
        CellIsRule(operator="greaterThan", formula=["0"], fill=PatternFill("solid", fgColor="FFFF00")),
    )
    cal.conditional_formatting.add(
        "B3:M3",
        CellIsRule(operator="lessThan", formula=["0"], fill=PatternFill("solid", fgColor="0000FF")),
    )
    wb.save(p)
    wb.close()

    result = update_master_journal_workbook_data_only(p, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(p)
    wb = load_workbook(p)
    cal = wb["P&L Calendar"]
    details = [d for d in _cf_rule_details(cal) if d[0] == "B3:M3"]
    assert details == []
    assert _cell_fill_rgb(_calendar_month_cell(cal, 2026, "May")) == "C6EFCE"
    assert _cell_fill_rgb(_calendar_month_cell(cal, 2026, "June")) == "FFC7CE"
    assert f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}5" in " ".join(_cf_ranges(wb["Trade Log"]))


def _trade_log_row_rule_details(ws):
    row_rules = []
    for cf_range, formulas, fill in _cf_rule_details(ws):
        if cf_range.startswith(f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}") and formulas and formulas[0].startswith('AND($'):
            for rules in ws.conditional_formatting._cf_rules.values():
                for rule in rules:
                    rule_formulas = [str(f) for f in (getattr(rule, "formula", None) or [])]
                    if rule_formulas == formulas:
                        row_rules.append((cf_range, formulas, fill, rule))
    return row_rules

def _trade_log_generated_value_fill_ranges(ws):
    out = []
    for key, rules in ws.conditional_formatting._cf_rules.items():
        sqref = str(key.sqref)
        for part in sqref.split():
            try:
                from openpyxl.utils.cell import range_boundaries
                min_col, min_row, max_col, _max_row = range_boundaries(part)
            except ValueError:
                continue
            if min_row >= 2 and 13 <= min_col <= max_col <= 17:
                for rule in rules:
                    formula = " ".join(str(f) for f in (getattr(rule, "formula", None) or []))
                    if getattr(rule, "type", None) == "cellIs" and formula.strip() == "0":
                        out.append((part, getattr(rule, "operator", None)))
    return out

def test_trade_log_row_rules_stop_if_true_and_no_generated_value_fill_overlap(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    row_rules = _trade_log_row_rule_details(ws)
    assert len(row_rules) == 2
    assert {fill for _range, _formulas, fill, _rule in row_rules} == {"C6EFCE", "FFC7CE"}
    assert all(getattr(rule, "stopIfTrue", None) is True for _range, _formulas, _fill, rule in row_rules)
    assert _trade_log_generated_value_fill_ranges(ws) == []

def test_trade_log_update_removes_stale_generated_value_fill_overlap(tmp_path: Path):
    from openpyxl.formatting.rule import CellIsRule

    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    ws.conditional_formatting.add(
        "M2:M99",
        CellIsRule(operator="notEqual", formula=["0"], fill=PatternFill("solid", fgColor="FFFF00")),
    )
    ws.conditional_formatting.add(
        "N2:P99",
        CellIsRule(operator="greaterThan", formula=["0"], fill=PatternFill("solid", fgColor="FFFF00")),
    )
    ws.conditional_formatting.add(
        "N2:P99",
        CellIsRule(operator="lessThan", formula=["0"], fill=PatternFill("solid", fgColor="0000FF")),
    )
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, sample_snapshot())
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    ws = load_workbook(out)["Trade Log"]
    assert _trade_log_generated_value_fill_ranges(ws) == []
    row_rules = _trade_log_row_rule_details(ws)
    assert len(row_rules) == 2
    assert all(getattr(rule, "stopIfTrue", None) is True for _range, _formulas, _fill, rule in row_rules)

def test_trade_log_saved_xml_row_rules_stop_if_true_without_overlap(tmp_path: Path):
    import zipfile
    import xml.etree.ElementTree as ET

    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    wb = load_workbook(out)
    trade_sheet_index = wb.sheetnames.index("Trade Log") + 1
    wb.close()
    with zipfile.ZipFile(out) as zf:
        xml = zf.read(f"xl/worksheets/sheet{trade_sheet_index}.xml")
    root = ET.fromstring(xml)
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    overlapping_value_refs = []
    row_rules = []
    for cf in root.findall("x:conditionalFormatting", ns):
        sqref = cf.attrib.get("sqref", "")
        rules = cf.findall("x:cfRule", ns)
        formulas = [rule.findtext("x:formula", default="", namespaces=ns) for rule in rules]
        if sqref.startswith(f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}") and any('="trade"' in formula for formula in formulas):
            row_rules.extend(rules)
        if sqref in {"M3:M4", "N3:P4"}:
            overlapping_value_refs.append(sqref)
    assert len(row_rules) == 2
    assert all(rule.attrib.get("stopIfTrue") == "1" for rule in row_rules)
    assert overlapping_value_refs == []


def _cell_fill_rgb(cell) -> str:
    rgb = str(getattr(cell.fill.fgColor, "rgb", "") or "")
    return rgb[-6:].upper() if getattr(cell.fill, "fill_type", None) == "solid" and rgb else ""

def _cell_font_rgb(cell) -> str:
    color = getattr(cell.font, "color", None)
    rgb = str(getattr(color, "rgb", "") or "")
    return rgb[-6:].upper() if rgb else ""

def _border_signature(cell):
    def _color_signature(color):
        if color is None:
            return None
        if color.type == "rgb":
            return ("rgb", str(color.rgb))
        if color.type == "indexed":
            return ("indexed", color.indexed)
        if color.type == "theme":
            return ("theme", color.theme, color.tint)
        return (color.type, str(getattr(color, color.type, "")))

    def _side_signature(side):
        if side is None:
            return None
        return (side.style, _color_signature(side.color))

    border = cell.border
    return tuple(_side_signature(side) for side in (border.left, border.right, border.top, border.bottom, border.diagonal))

def _cf_fill_intersects(ws, target_range: str, fill_rgb: str) -> bool:
    target_min_col, target_min_row, target_max_col, target_max_row = range_boundaries(target_range)
    for key, rules in ws.conditional_formatting._cf_rules.items():
        for part in str(key.sqref).split():
            min_col, min_row, max_col, max_row = range_boundaries(part)
            if max_col < target_min_col or target_max_col < min_col or max_row < target_min_row or target_max_row < min_row:
                continue
            for rule in rules:
                color = getattr(getattr(getattr(rule, "dxf", None), "fill", None), "fgColor", None)
                rgb = str(getattr(color, "rgb", "") or "")[-6:].upper()
                if rgb == fill_rgb:
                    return True
    return False


def _trade_log_row_by_id(ws, row_id: str) -> int:
    rid_col = _header_col(ws, "Row ID")
    for row in range(2, ws.max_row + 1):
        if str(ws.cell(row, rid_col).value or "") == row_id:
            return row
    raise AssertionError(f"missing row id {row_id!r}")


def test_generated_workbook_repairs_stats1_stats2_and_calendar_structure(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][0]["pattern"] = "Channel"
    snapshot["items"][1]["pattern"] = "Range"
    snapshot["items"].append({
        "id": "structure-drawdown-balance-point",
        "row_type": "trade",
        "account": "OANDA DEMO",
        "asset_class": "fx",
        "symbol": "EURUSD",
        "side": "SELL",
        "open_time": "2026-05-02T01:00:00Z",
        "close_time": "2026-05-02T02:00:00Z",
        "net_profit": -20.0,
        "result_pct": -0.2,
        "r_multiple": -0.2,
        "analysis_balance_after_trade": 980.0,
        "trade_duration_seconds": 3600,
    })
    out = tmp_path / "structure-regressions.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    stats1 = wb[STATS1_SHEET]
    stats2 = wb[STATS2_SHEET]
    cal = wb["P&L Calendar"]

    assert stats1.freeze_panes == "B2"
    rows_by_label = {
        str(stats1.cell(row, 1).value or "").strip(): row
        for row in range(1, stats1.max_row + 1)
    }
    assert stats1.cell(rows_by_label["Min drawdown"], 2).value is not None
    assert stats1.cell(rows_by_label["Avg drawdown"], 2).value is not None
    assert stats1.cell(rows_by_label["Max drawdown"], 2).value is not None
    assert stats1.cell(rows_by_label["Most wins"], 2).value
    assert stats1.cell(rows_by_label["Most losses"], 2).value
    for label in ("Most Profitable", "Least Profitable"):
        row = rows_by_label[label]
        for col in (3, 4):
            assert _cell_fill_rgb(stats1.cell(row, col)) not in {PROFIT_FILL, LOSS_FILL}
        assert not _cf_fill_intersects(stats1, f"C{row}:D{row}", PROFIT_FILL)
        assert not _cf_fill_intersects(stats1, f"C{row}:D{row}", LOSS_FILL)

    assert _cf_fill_intersects(stats2, "E3:E12", PROFIT_FILL)
    assert _cf_fill_intersects(stats2, "E3:E12", LOSS_FILL)
    assert cal.freeze_panes == "B2"
    assert cal["A1"].value == "Month"
    assert cal["B1"].value == 2026
    assert [cal.cell(row, 1).value for row in range(2, 14)] == [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    assert not any(str(cal.cell(row, 1).value or "").endswith(" Trades") for row in range(2, cal.max_row + 1))
    assert isinstance(cal["B6"].value, str) and re.match(r"^-?\d+\.\d{2}%, \d+ trades?$", cal["B6"].value)
    wb.close()


def test_update_normalizes_every_trade_log_data_row_to_row_5_height(tmp_path: Path):
    snapshot = sample_snapshot()
    template = dict(snapshot["items"][0])
    snapshot["items"] = [
        {
            **template,
            "id": f"height-{idx}",
            "open_time": f"2026-05-{(idx % 28) + 1:02d}T00:00:00Z",
            "close_time": f"2026-05-{(idx % 28) + 1:02d}T01:00:00Z",
            "net_profit": 10.0 if idx % 2 else -5.0,
            "result_pct": 1.0 if idx % 2 else -0.5,
        }
        for idx in range(1, 31)
    ]
    path = tmp_path / "trade-log-heights.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    trade_log = wb["Trade Log"]
    trade_log.row_dimensions[5].height = 21.5
    trade_log.row_dimensions[28].height = 60.0
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    out = load_workbook(path)
    try:
        trade_log = out["Trade Log"]
        source_height = trade_log.row_dimensions[5].height
        assert source_height == pytest.approx(TRADE_LOG_DATA_ROW_HEIGHT)
        for row in range(TRADE_LOG_DATA_START_ROW, TRADE_LOG_DATA_START_ROW + len(snapshot["items"])):
            assert trade_log.row_dimensions[row].height == pytest.approx(source_height)
    finally:
        out.close()


def test_trade_log_direct_row_fills_cover_winning_and_losing_rows(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(sample_snapshot(), out)
    ws = load_workbook(out)["Trade Log"]
    winning_row = _trade_log_row_by_id(ws, "t1")
    losing_row = _trade_log_row_by_id(ws, "t2")
    checked_cols = [1, 3, _header_col(ws, "Net P/L"), len(TRADE_LOG_HEADERS)]
    assert [get_column_letter(col) for col in checked_cols] == [
        "A",
        "C",
        get_column_letter(_header_col(ws, "Net P/L")),
        get_column_letter(len(TRADE_LOG_HEADERS)),
    ]
    assert all(_cell_fill_rgb(ws.cell(winning_row, col)) == "C6EFCE" for col in checked_cols)
    assert all(_cell_fill_rgb(ws.cell(losing_row, col)) == "FFC7CE" for col in checked_cols)


def test_trade_log_direct_row_fills_skip_non_trade_and_zero_rows(tmp_path: Path):
    snap = sample_snapshot()
    snap["items"] = [
        {"id": "win", "row_type": "trade", "account": "A", "symbol": "EURUSD", "open_time": "2026-01-01", "close_time": "2026-01-01", "net_profit": 1.0},
        {"id": "zero", "row_type": "trade", "account": "A", "symbol": "EURUSD", "open_time": "2026-01-02", "close_time": "2026-01-02", "net_profit": 0.0},
        {"id": "cash", "row_type": "cashflow", "account": "A", "symbol": "CASH", "open_time": "2026-01-03", "close_time": "2026-01-03", "net_profit": -50.0, "cashflow_amount": -50.0},
        {"id": "reval", "row_type": "monthly_aud_reval", "account": "A", "period_month": "2026-01-31", "net_profit": 25.0, "result_cash": 25.0},
    ]
    out = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(snap, out)
    ws = load_workbook(out)["Trade Log"]
    assert _cell_fill_rgb(ws.cell(_trade_log_row_by_id(ws, "win"), 1)) == "C6EFCE"
    for row_id in ["zero", "cash", "reval"]:
        row = _trade_log_row_by_id(ws, row_id)
        assert all(_cell_fill_rgb(ws.cell(row, col)) == "" for col in [1, 3, _header_col(ws, "Net P/L"), len(TRADE_LOG_HEADERS)])


def test_update_data_only_restores_trade_log_direct_row_fills(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    ws = wb["Trade Log"]
    winning_row = _trade_log_row_by_id(ws, "t1")
    for col in range(1, len(TRADE_LOG_HEADERS) + 1):
        ws.cell(winning_row, col).fill = PatternFill()
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    ws = load_workbook(out)["Trade Log"]
    winning_row = _trade_log_row_by_id(ws, "t1")
    assert all(_cell_fill_rgb(ws.cell(winning_row, col)) == "C6EFCE" for col in [1, 3, _header_col(ws, "Net P/L"), len(TRADE_LOG_HEADERS)])


def test_preservation_mode_reapplies_trade_log_fills_and_current_cf_range(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    snap["items"].extend([
        {
            "id": "zero-trade",
            "row_type": "trade",
            "account": "OANDA DEMO",
            "symbol": "AUDUSD",
            "side": "BUY",
            "open_time": "2026-05-03T00:00:00Z",
            "close_time": "2026-05-03T01:00:00Z",
            "net_profit": 0.0,
        },
        {
            "id": "cashflow-row",
            "row_type": "cashflow",
            "account": "OANDA DEMO",
            "symbol": "CASHFLOW",
            "open_time": "2026-05-04T00:00:00Z",
            "close_time": "2026-05-04T00:00:00Z",
            "cashflow_amount": 100.0,
            "net_profit": 100.0,
        },
        {
            "id": "monthly_aud_reval:bybit_live:2026-05",
            "row_type": "monthly_aud_reval",
            "account": "Bybit Live",
            "account_label": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "open_time": "2026-05-01T00:00:00Z",
            "close_time": "2026-05-31T23:59:59Z",
            "result_cash": -25.0,
            "result_currency": "AUD",
        },
    ])
    build_master_journal_workbook(snap, out)

    wb = load_workbook(out)
    ws = wb["Trade Log"]
    winning_row = _trade_log_row_by_id(ws, "t1")
    losing_row = _trade_log_row_by_id(ws, "t2")
    zero_row = _trade_log_row_by_id(ws, "zero-trade")
    cashflow_row = _trade_log_row_by_id(ws, "cashflow-row")
    monthly_row = _trade_log_row_by_id(ws, "monthly_aud_reval:bybit_live:2026-05")
    last_populated_row = monthly_row
    for col in range(1, len(TRADE_LOG_HEADERS) + 1):
        ws.cell(winning_row, col).fill = PatternFill()
        ws.cell(zero_row, col).fill = PatternFill("solid", fgColor=LOSS_FILL)
        ws.cell(cashflow_row, col).fill = PatternFill("solid", fgColor=PROFIT_FILL)
        ws.cell(monthly_row, col).fill = PatternFill("solid", fgColor=LOSS_FILL)

    net_pl_cell = ws.cell(winning_row, _header_col(ws, "Net P/L"))
    net_pl_cell.border = Border(
        left=Side(style="double", color="FF123456"),
        right=Side(style="thick", color="FF654321"),
    )
    expected_border = _border_signature(net_pl_cell)
    symbol_cell = ws.cell(winning_row, _header_col(ws, "Symbol"))
    symbol_cell.comment = Comment("authored comment", "Trader")
    symbol_cell.hyperlink = "https://example.com/authored-trade"
    ws.column_dimensions["A"].width = 27.25
    ws.row_dimensions[winning_row].height = 31.5

    row_type_letter = get_column_letter(_header_col(ws, "Row Type"))
    net_pl_letter = get_column_letter(_header_col(ws, "Net P/L"))
    last_col_letter = get_column_letter(len(TRADE_LOG_HEADERS))
    stale_range = f"A{TRADE_LOG_DATA_START_ROW}:{last_col_letter}{winning_row}"
    ws.conditional_formatting._cf_rules.clear()
    ws.conditional_formatting.add(
        stale_range,
        FormulaRule(
            formula=[f'AND(${row_type_letter}{TRADE_LOG_DATA_START_ROW}="trade",${net_pl_letter}{TRADE_LOG_DATA_START_ROW}>0)'],
            fill=PatternFill("solid", fgColor=PROFIT_FILL),
        ),
    )
    ws.conditional_formatting.add(
        stale_range,
        FormulaRule(
            formula=[f'AND(${row_type_letter}{TRADE_LOG_DATA_START_ROW}="trade",${net_pl_letter}{TRADE_LOG_DATA_START_ROW}<0)'],
            fill=PatternFill("solid", fgColor=LOSS_FILL),
        ),
    )
    ws.cell(last_populated_row + 10, 1).fill = PatternFill("solid", fgColor=LOSS_FILL)
    wb.save(out)
    wb.close()

    result = update_master_journal_workbook_data_only(
        out,
        snap,
        preserve_existing_layout=True,
    )
    assert result["ok"] is True
    assert result["diagnostics"]["reapplied_generated_trade_log_formatting_after_layout_restore"] is True
    Path(result["candidate_path"]).replace(out)

    wb = load_workbook(out)
    ws = wb["Trade Log"]
    checked_cols = [1, 3, _header_col(ws, "Net P/L"), len(TRADE_LOG_HEADERS)]
    assert all(_cell_fill_rgb(ws.cell(winning_row, col)) == "C6EFCE" for col in checked_cols)
    assert all(_cell_fill_rgb(ws.cell(losing_row, col)) == "FFC7CE" for col in checked_cols)
    for row in (zero_row, cashflow_row, monthly_row):
        assert all(_cell_fill_rgb(ws.cell(row, col)) == "" for col in checked_cols)

    expected_range = f"A{TRADE_LOG_DATA_START_ROW}:{last_col_letter}{last_populated_row}"
    row_rules = [detail for detail in _cf_rule_details(ws) if detail[0] == expected_range]
    assert len(row_rules) == 2
    assert stale_range not in _cf_ranges(ws)
    assert _border_signature(ws.cell(winning_row, _header_col(ws, "Net P/L"))) == expected_border
    assert ws.column_dimensions["A"].width == pytest.approx(27.25)
    assert ws.row_dimensions[winning_row].height == pytest.approx(31.5)
    symbol_cell = ws.cell(winning_row, _header_col(ws, "Symbol"))
    assert symbol_cell.comment is not None and symbol_cell.comment.text == "authored comment"
    assert symbol_cell.hyperlink is not None and symbol_cell.hyperlink.target == "https://example.com/authored-trade"
    wb.close()


def test_preservation_mode_moves_trade_presentation_with_row_id_after_monthly_dedupe(
    tmp_path: Path,
):
    out = tmp_path / "Trading Journal.xlsx"
    monthly_id = "monthly_aud_reval:bybit_live:2026-05"
    snap = sample_snapshot()
    snap["items"].insert(
        0,
        {
            "id": monthly_id,
            "row_type": "monthly_aud_reval",
            "account": "Bybit Live",
            "account_label": "Bybit Live",
            "symbol": "MONTHLY AUD P/L",
            "open_time": "2026-05-01T00:00:00Z",
            "close_time": "2026-05-31T23:59:59Z",
            "result_cash": -25.0,
            "result_currency": "AUD",
        },
    )
    build_master_journal_workbook(snap, out)

    wb = load_workbook(out)
    ws = wb["Trade Log"]
    monthly_row = _trade_log_row_by_id(ws, monthly_id)
    ws.insert_rows(monthly_row + 1)
    for col in range(1, len(TRADE_LOG_HEADERS) + 1):
        source = ws.cell(monthly_row, col)
        duplicate = ws.cell(monthly_row + 1, col)
        duplicate.value = source.value
        duplicate._style = copy(source._style)
        duplicate._hyperlink = copy(getattr(source, "hyperlink", None))
        duplicate.comment = copy(getattr(source, "comment", None))
        source.fill = PatternFill("solid", fgColor=LOSS_FILL)
        duplicate.fill = PatternFill("solid", fgColor=LOSS_FILL)

    styled_row = _trade_log_row_by_id(ws, "t1")
    net_pl_col = _header_col(ws, "Net P/L")
    symbol_col = _header_col(ws, "Symbol")
    manual_border = Border(
        left=Side(style="double", color="FF123456"),
        right=Side(style="thick", color="FF654321"),
        top=Side(style="dashed", color="FFABCDEF"),
        bottom=Side(style="dotted", color="FF111111"),
    )
    ws.cell(styled_row, net_pl_col).border = manual_border
    expected_border = _border_signature(ws.cell(styled_row, net_pl_col))
    ws.cell(styled_row, symbol_col).comment = Comment(
        "row-aware authored comment", "Trader"
    )
    ws.cell(styled_row, symbol_col).hyperlink = (
        "https://example.com/row-aware-authored-trade"
    )
    styled_dimension = ws.row_dimensions[styled_row]
    styled_dimension.height = 15.0
    styled_dimension.hidden = False
    styled_dimension.outlineLevel = 0
    styled_dimension.collapsed = False
    styled_dimension.thickTop = False
    styled_dimension.thickBot = True
    expected_row_dimension = {
        "height": 15.0,
        "hidden": False,
        "outlineLevel": 0,
        "collapsed": False,
        "style_id": 0,
        "thickTop": False,
        "thickBot": True,
    }


    assert (
        mjw._dimension_contract(styled_dimension, column=False)
        == expected_row_dimension
    )
    for col in range(1, len(TRADE_LOG_HEADERS) + 1):
        ws.cell(styled_row, col).fill = PatternFill()
    wb.save(out)
    wb.close()

    parsed = read_master_journal_source(out)
    assert parsed["diagnostics"]["duplicate_monthly_aud_reval_rows_removed"] == 1
    assert [row.get("id") for row in parsed["items"]].count(monthly_id) == 1

    result = update_master_journal_workbook_data_only(
        out,
        parsed,
        preserve_existing_layout=True,
    )
    assert result["ok"] is True
    assert result["diagnostics"][
        "trade_log_row_presentations_restored_by_row_id"
    ] == len(parsed["items"])
    Path(result["candidate_path"]).replace(out)

    wb = load_workbook(out)
    try:
        ws = wb["Trade Log"]
        moved_row = _trade_log_row_by_id(ws, "t1")
        assert moved_row == styled_row - 1
        assert _border_signature(ws.cell(moved_row, net_pl_col)) == expected_border
        symbol_cell = ws.cell(moved_row, symbol_col)
        assert symbol_cell.comment is not None
        assert symbol_cell.comment.text == "row-aware authored comment"
        assert symbol_cell.hyperlink is not None
        assert (
            symbol_cell.hyperlink.target
            == "https://example.com/row-aware-authored-trade"
        )
        assert (
            mjw._dimension_contract(
                ws.row_dimensions[moved_row],
                column=False,
            )
            == expected_row_dimension
        )
        assert ws.row_dimensions[styled_row].thickBot is False
        assert all(
            _cell_fill_rgb(ws.cell(moved_row, col)) == "C6EFCE"
            for col in range(1, len(TRADE_LOG_HEADERS) + 1)
        )

        monthly_rows = [
            row
            for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)
            if str(ws.cell(row, _header_col(ws, "Row ID")).value or "")
            == monthly_id
        ]
        assert len(monthly_rows) == 1
        assert all(
            _cell_fill_rgb(ws.cell(monthly_rows[0], col)) == ""
            for col in range(1, len(TRADE_LOG_HEADERS) + 1)
        )

        last_populated_row = max(
            row
            for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)
            if any(
                ws.cell(row, col).value not in (None, "")
                for col in range(1, len(TRADE_LOG_HEADERS) + 1)
            )
        )
        expected_range = (
            f"A{TRADE_LOG_DATA_START_ROW}:"
            f"{get_column_letter(len(TRADE_LOG_HEADERS))}{last_populated_row}"
        )
        row_rules = [
            detail for detail in _cf_rule_details(ws) if detail[0] == expected_range
        ]
        assert len(row_rules) == 2
    finally:
        wb.close()


def test_preservation_mode_restores_authored_formula_without_stale_row_values(
    tmp_path: Path,
):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    snap["items"][0]["commission"] = 1.25
    snap["items"][1]["commission"] = 2.5
    build_master_journal_workbook(snap, out)

    wb = load_workbook(out, data_only=False)
    ws = wb["Trade Log"]
    unaffected_row = _trade_log_row_by_id(ws, "t2")
    formula_col = _header_col(ws, "Commission")
    authored_formula = "=ROUND(1.2345,2)"
    ws.cell(unaffected_row, formula_col).value = authored_formula
    changed_row = _trade_log_row_by_id(ws, "t1")
    net_pl_col = _header_col(ws, "Net P/L")
    ws.cell(changed_row, net_pl_col).value = -999.0
    wb.save(out)
    wb.close()

    snap["items"][0]["net_profit"] = 321.25
    snap["items"][0]["commission"] = 1.75
    result = update_master_journal_workbook_data_only(
        out,
        snap,
        preserve_existing_layout=True,
    )

    assert result["ok"] is True
    assert result["diagnostics"][
        "trade_log_formula_cells_restored_by_row_id"
    ] == 1
    assert result["diagnostics"][
        "trade_log_formula_rows_restored_by_row_id"
    ] == 1
    Path(result["candidate_path"]).replace(out)

    wb = load_workbook(out, data_only=False)
    try:
        ws = wb["Trade Log"]
        unaffected_row = _trade_log_row_by_id(ws, "t2")
        changed_row = _trade_log_row_by_id(ws, "t1")
        assert ws.cell(unaffected_row, formula_col).value == authored_formula
        assert ws.cell(changed_row, net_pl_col).value == pytest.approx(321.25)
        assert ws.cell(changed_row, formula_col).value == pytest.approx(1.75)
    finally:
        wb.close()


def test_data_only_update_preserves_manual_trade_log_borders(tmp_path: Path):
    out = tmp_path / "Trading Journal.xlsx"
    snap = sample_snapshot()
    build_master_journal_workbook(snap, out)
    wb = load_workbook(out)
    try:
        ws = wb["Trade Log"]
        headers = _trade_log_header_map(ws)
        target_borders = {
            (TRADE_LOG_DATA_START_ROW, headers["Open Time"]): Border(
                left=Side(style="double", color="FF123456"),
                right=Side(style="thick", color="FF654321"),
                top=Side(style="dashed", color="FFABCDEF"),
                bottom=Side(style="dotted", color="FF111111"),
            ),
            (TRADE_LOG_DATA_START_ROW, headers["Net P/L"]): Border(
                left=Side(style="thick", color="FF222222"),
                right=Side(style="double", color="FF333333"),
                top=Side(style="medium", color="FF444444"),
                bottom=Side(style="dashDot", color="FF555555"),
            ),
            (TRADE_LOG_DATA_START_ROW + 1, headers["Symbol"]): Border(
                left=Side(style="slantDashDot", color="FF666666"),
                right=Side(style="dashed", color="FF777777"),
                top=Side(style="thick", color="FF888888"),
                bottom=Side(style="double", color="FF999999"),
            ),
        }
        before = {}
        for (row, col), border in target_borders.items():
            ws.cell(row, col).border = border
            before[(row, col)] = _border_signature(ws.cell(row, col))
        wb.save(out)
    finally:
        wb.close()

    result = update_master_journal_workbook_data_only(out, snap)
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(out)
    wb = load_workbook(out)
    try:
        ws = wb["Trade Log"]
        for (row, col), signature in before.items():
            assert _border_signature(ws.cell(row, col)) == signature
    finally:
        wb.close()


def _dashboard_core_labels(ws):
    winners_row = next(row for row in range(1, ws.max_row + 1) if ws.cell(row, 1).value == "Winners")
    return [str(ws.cell(row, 1).value or "").strip() for row in range(1, winners_row)]

def _swap_dashboard_test_rows(ws, first: int, second: int) -> None:
    for col in range(1, ws.max_column + 1):
        a = ws.cell(first, col)
        b = ws.cell(second, col)
        a_value, b_value = a.value, b.value
        a_style, b_style = copy(a._style), copy(b._style)
        a_alignment, b_alignment = copy(a.alignment), copy(b.alignment)
        a.value, b.value = b_value, a_value
        a._style, b._style = b_style, a_style
        a.alignment, b.alignment = b_alignment, a_alignment

def test_generated_dashboard_layout_percentages_semantic_fills_and_labels(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["balances"].extend([
        {"account_label": "Bybit Demo", "balance": 25.0, "currency": "USDT"},
        {"account_label": "OANDA DEMO", "balance": 900.0, "currency": "AUD"},
    ])
    out = tmp_path / "generated-dashboard-formatting.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    dash = wb[STATS1_SHEET]
    detail = wb[STATS2_SHEET]

    labels = _dashboard_core_labels(dash)
    assert "Max gain" not in labels
    assert labels[-11:] == [
        "Min duration", "Avg duration",
        "Avg winning trade duration", "Avg losing trade duration",
        "Max duration",
        "Min Move to Break Even", "Average Move to Break Even", "Max Move to Break Even",
        "Min Move to Profit", "Average Move to Profit", "Max Move to Profit",
    ]
    assert detail["E2"].value == "Net P/L Percentage"
    assert any(detail.cell(row, 5).value not in (None, "") for row in range(3, 12))
    assert all(detail.cell(row, col).value in (None, "") for row in range(1, 12) for col in range(6, 15))
    assert "BYBIT DEMO" in _dashboard_account_balances(detail)

    assert 0 < dash["C8"].value < 1
    assert -1 <= dash["D8"].value < 0
    assert dash["B9"].value == pytest.approx(0.4)
    assert dash["C9"].value == pytest.approx(1.2)
    assert dash["D9"].value == pytest.approx(-0.8)
    assert dash["C10"].value == pytest.approx(0.023)
    assert dash["C11"].value == pytest.approx(0.0)
    assert dash["D10"].value == pytest.approx(0.0)
    assert dash["D11"].value == pytest.approx(0.011)
    for coordinate in ("C8", "D8", "C10", "D10", "C11", "D11"):
        assert dash[coordinate].number_format == "0.00%"
        assert not any(token in dash[coordinate].number_format.upper() for token in ("AUD", "USDT", "$"))
    for coordinate in ("B9", "C9", "D9"):
        assert dash[coordinate].number_format == '0.000"R"'

    rows_by_label = {str(dash.cell(row, 1).value or "").strip(): row for row in range(1, dash.max_row + 1)}
    green = [
        (rows_by_label[label], col)
        for label in ("Wins", "Gross percent gain", "Gross IR gain")
        for col in (2, 3, 4)
    ]
    red = [
        (rows_by_label[label], col)
        for label in ("Losses", "Gross percent loss", "Gross IR loss")
        for col in (2, 3, 4)
    ]
    assert all(_cell_fill_rgb(dash.cell(row, col)) == "C6EFCE" for row, col in green)
    assert all(_cell_font_rgb(dash.cell(row, col)) == "006100" for row, col in green)
    assert all(_cell_fill_rgb(dash.cell(row, col)) == "FFC7CE" for row, col in red)
    assert all(_cell_font_rgb(dash.cell(row, col)) == "9C0006" for row, col in red)
    assert not _cf_fill_intersects(dash, "B11:D11", "FFC7CE")

    wb.close()

def test_update_repairs_dashboard_order_source_style_max_gain_and_stale_cf(tmp_path: Path):
    from openpyxl.formatting.rule import CellIsRule

    snapshot = sample_snapshot()
    snapshot["balances"].extend([
        {"account_label": "Bybit Demo", "balance": 25.0, "currency": "USDT"},
        {"account_label": "OANDA DEMO", "balance": 900.0, "currency": "AUD"},
    ])
    path = tmp_path / "dashboard-repair.xlsx"
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    dash = wb[STATS1_SHEET]
    detail = wb[STATS2_SHEET]

    # Recreate legacy core rows where expectancy sat below streak rows and the
    # displayed Net P/L Percentage was a grey mixed-currency diagnostic.
    _swap_dashboard_test_rows(dash, 14, 16)
    _swap_dashboard_test_rows(dash, 15, 17)
    dash["B8"] = "Unavailable: mixed currencies"
    dash["B8"].fill = PatternFill("solid", fgColor="FFEAF2F8")
    dash["B8"].number_format = "General"

    # Recreate an obsolete generated Max gain pair below the current Dashboard.
    dash["A83"] = "Max gain"
    dash["C83"] = 316.5
    dash["D83"] = 9.75
    dash["C83"].number_format = '#,##0.00 "AUD"'
    dash["D83"].number_format = '#,##0.00 "USDT"'
    dash["A84"] = "Source"
    dash["C84"] = "USDCAD"
    dash["D84"] = "BTCUSDT"
    stale_red = CellIsRule(operator="notEqual", formula=["0"], fill=PatternFill("solid", fgColor="FFC7CE"), font=Font(color="9C0006"))
    dash.conditional_formatting.add("B11:B12", stale_red)
    dash.conditional_formatting.add("C10:D12", copy(stale_red))
    dash.conditional_formatting.add("B48:B74 B81:B82", copy(stale_red))
    dash.conditional_formatting.add(
        "E20",
        CellIsRule(operator="equal", formula=["5"], fill=PatternFill("solid", fgColor="FFF2CC")),
    )
    for row in range(3, detail.max_row + 1):
        if detail.cell(row, 1).value == "BYBIT DEMO":
            detail.cell(row, 1).value = "Bybit Demo"
    wb.save(path)
    wb.close()

    result = update_master_journal_workbook_data_only(path, snapshot)
    assert result["ok"] is True
    assert result["diagnostics"]["removed_dashboard_metric_rows"]["Max gain"] == 2
    Path(result["candidate_path"]).replace(path)
    wb = load_workbook(path)
    dash = wb[STATS1_SHEET]
    detail = wb[STATS2_SHEET]
    labels = _dashboard_core_labels(dash)
    assert "Max gain" not in labels
    assert detail["E2"].value == "Net P/L Percentage"
    assert any(detail.cell(row, 5).value not in (None, "") for row in range(3, 12))
    assert all(detail.cell(row, col).value in (None, "") for row in range(1, 12) for col in range(6, 15))
    assert "BYBIT DEMO" in _dashboard_account_balances(detail)
    assert dash["A14"].value == "Percentage expectancy"
    assert dash["A15"].value == "R expectancy"
    assert dash["B8"].value == pytest.approx(0.012)
    assert dash["B8"].number_format == "0.00%"
    rows_by_label = {str(dash.cell(row, 1).value or "").strip(): row for row in range(1, dash.max_row + 1)}
    for label in ("Net P/L Percentage", "Gross percent gain", "Gross percent loss", "Percentage expectancy"):
        assert all(dash.cell(rows_by_label[label], col).number_format == "0.00%" for col in (3, 4))
    for label in ("Net P/L R multiples", "Gross IR gain", "Gross IR loss", "R expectancy"):
        assert all(dash.cell(rows_by_label[label], col).number_format == '0.000"R"' for col in (3, 4))
    for label in ("Gross percent gain", "Gross IR gain"):
        assert all(_cell_fill_rgb(dash.cell(rows_by_label[label], col)) == "C6EFCE" for col in (2, 3, 4))
        assert all(_cell_font_rgb(dash.cell(rows_by_label[label], col)) == "006100" for col in (2, 3, 4))
    for label in ("Gross percent loss", "Gross IR loss"):
        assert all(_cell_fill_rgb(dash.cell(rows_by_label[label], col)) == "FFC7CE" for col in (2, 3, 4))
        assert all(_cell_font_rgb(dash.cell(rows_by_label[label], col)) == "9C0006" for col in (2, 3, 4))
        assert not _cf_fill_intersects(dash, f"B{rows_by_label[label]}:D{rows_by_label[label]}", "FFC7CE")
    for target in ("B49:B54", "B57:B62", "B64:B73", "B75:B90"):
        assert not _cf_fill_intersects(dash, target, "FFC7CE")
    assert _cf_fill_intersects(dash, "E20", "FFF2CC")
    wb.close()


def test_generated_calendar_and_instrument_averages_use_direct_semantic_fills(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][1]["close_time"] = "2026-06-02T02:00:00Z"
    snapshot["stats"]["by_instrument"][0].update({
        "long_wins": 1,
        "long_losses": 0,
        "short_wins": 0,
        "short_losses": 0,
        "net_result_pct": -2.5,
        "avg_result_pct": -1.25,
    })
    out = tmp_path / "semantic-tables.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)

    inst = wb[SYMBOLS_SHEET]
    assert inst.freeze_panes == "B3"
    headers = _instrument_averages_header_map(inst)
    row = INSTRUMENT_AVERAGES_DATA_START_ROW
    for header in ("Wins", "Long wins", "Short wins"):
        assert _cell_fill_rgb(inst.cell(row, headers[header])) == "C6EFCE"
    for header in ("Losses", "Long losses", "Short losses"):
        assert _cell_fill_rgb(inst.cell(row, headers[header])) == "FFC7CE"
    for header in ("Net P/L %", "Avg P/L %"):
        assert _cell_fill_rgb(inst.cell(row, headers[header])) == "C6EFCE"
        assert inst.cell(row, headers[header]).value == pytest.approx(0.023)
    assert _cell_fill_rgb(inst.cell(row, headers["Trades"])) == ""
    assert _cell_fill_rgb(inst.cell(row, headers["Win Rate %"])) == ""
    assert inst.cell(row, headers["Net P/L %"]).number_format == "0.00%"
    assert inst.cell(row, headers["Avg P/L %"]).number_format == "0.00%"
    assert inst.cell(row, headers["Avg duration (DD:HH:MM:SS)"]).number_format == "General"
    assert _parse_duration_text(inst.cell(row, headers["Avg duration (DD:HH:MM:SS)"]).value) is not None

    cal = wb["P&L Calendar"]
    assert cal["A1"].value == "Month"
    assert cal["B1"].value == 2026
    assert cal["A6"].value == "May"
    assert cal["A7"].value == "June"
    assert cal["B6"].value == "2.30%, +1.20R, 1 trade"
    assert cal["B7"].value == "-1.10%, -0.80R, 1 trade"
    assert _cell_fill_rgb(cal["B6"]) == "C6EFCE"
    assert _cell_fill_rgb(cal["B7"]) == "FFC7CE"
    wb.close()


def test_adaptive_trade_formats_keep_tiny_nonzero_values_visible(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["items"][0]["result_pct"] = 0.000001
    snapshot["items"][0]["r_multiple"] = 0.000001
    out = tmp_path / "adaptive.xlsx"
    build_master_journal_workbook(snapshot, out)
    ws = load_workbook(out)["Trade Log"]
    row = _trade_data_row()
    profit = ws.cell(row, _header_col(ws, "Profit %"))
    r_multiple = ws.cell(row, _header_col(ws, "R-Multiple"))
    assert profit.value != 0
    assert r_multiple.value != 0
    assert profit.number_format == adaptive_percent_number_format(profit.value)
    assert r_multiple.number_format == adaptive_number_format(r_multiple.value)
    assert profit.number_format != "0.00%"
    assert r_multiple.number_format != "0.00"


def test_trade_folder_resolver_exact_match_and_ambiguity(tmp_path: Path, monkeypatch):
    forex = tmp_path / "FOREX"
    crypto = tmp_path / "CRYPTO"
    fx_folder = forex / "2025" / "F1024 XAGUSD"
    fx_folder.mkdir(parents=True)
    (forex / "2025" / "F10240 WRONG").mkdir()
    january = crypto / "2025" / "JAN" / "C05 BTC"
    february = crypto / "2025" / "FEB" / "C05 ETH"
    january.mkdir(parents=True)
    february.mkdir(parents=True)

    target, reason = resolve_trade_folder_link("F1024", forex_root=forex, crypto_root=crypto)
    assert reason is None
    assert target == fx_folder.resolve().as_uri()

    target, reason = resolve_trade_folder_link(
        "C05", open_time="2025-02-10", forex_root=forex, crypto_root=crypto
    )
    assert reason is None
    assert target == february.resolve().as_uri()

    target, reason = resolve_trade_folder_link(
        "C05", open_time="2025-03-10", forex_root=forex, crypto_root=crypto
    )
    assert target is None
    assert reason == "ambiguous_trade_folder"

    env_crypto = tmp_path / "env" / "CRYPTO"
    env_folder = env_crypto / "2026" / "JAN" / "C107 BTCUSDT"
    env_folder.mkdir(parents=True)
    zero_padded_folder = env_crypto / "2026" / "FEB" / "C030 ADAUSDT"
    zero_padded_folder.mkdir(parents=True)
    nested_chart_folder = env_crypto / "2026" / "APR" / "C5" / "30"
    nested_chart_folder.mkdir(parents=True)
    (env_crypto / "2026" / "JUL" / "C30").mkdir(parents=True)
    (env_crypto / "2026" / "APR" / "C300").mkdir(parents=True)
    nested_file = env_crypto / "2026" / "MAR" / "screenshots" / "C108 BTCUSDT.png"
    nested_file.parent.mkdir(parents=True)
    nested_file.write_text("capture", encoding="utf-8")
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(env_crypto))
    diagnostics = {}
    target, reason = resolve_trade_folder_link(
        "C107", open_time="2026-01-10", diagnostics=diagnostics
    )
    assert reason is None
    assert target == env_folder.resolve().as_uri()
    assert diagnostics["checked_roots"][0] == str(env_crypto)
    target, reason = resolve_trade_folder_link("C30", open_time="2026-02-10")
    assert reason is None
    assert target == zero_padded_folder.resolve().as_uri()
    target, reason = resolve_trade_folder_link("C30", open_time="2026-04-10")
    assert reason is None
    assert target == nested_chart_folder.resolve().as_uri()
    target, reason = resolve_trade_folder_link("C300", open_time="2026-04-10")
    assert reason is None
    assert target == (env_crypto / "2026" / "APR" / "C300").resolve().as_uri()
    target, reason = resolve_trade_folder_link("C108", open_time="2026-03-10")
    assert reason is None
    assert target == nested_file.resolve().as_uri()

    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    for col, header in enumerate(TRADE_LOG_HEADERS, start=1):
        ws.cell(1, col, header)
    _ensure_trade_log_schema(ws)
    headers = _trade_log_header_map(ws)
    ws.cell(TRADE_LOG_DATA_START_ROW, headers[TRADE_NUMBER_HEADER]).value = "C107"
    ws.cell(TRADE_LOG_DATA_START_ROW, headers["Open Time"]).value = "2026-01-10"
    ws.cell(TRADE_LOG_DATA_START_ROW + 1, headers[TRADE_NUMBER_HEADER]).value = "C999"
    existing_target = (tmp_path / "existing").resolve().as_uri()
    ws.cell(TRADE_LOG_DATA_START_ROW + 1, headers[TRADE_NUMBER_HEADER]).hyperlink = existing_target
    link_diagnostics = {}
    _apply_trade_number_hyperlinks(ws, link_diagnostics)
    assert ws.cell(TRADE_LOG_DATA_START_ROW, headers[TRADE_NUMBER_HEADER]).hyperlink.target == env_folder.resolve().as_uri()
    assert ws.cell(TRADE_LOG_DATA_START_ROW + 1, headers[TRADE_NUMBER_HEADER]).hyperlink.target == existing_target
    assert link_diagnostics["trade_number_hyperlinks_added"] == 1
    unresolved = link_diagnostics["trade_number_hyperlink_unresolved"]
    assert unresolved[0]["trade_number"] == "C999"
    assert unresolved[0]["checked_roots"][0] == str(env_crypto)
    assert unresolved[0]["preserved_existing_hyperlink"] is True


def test_result_percentage_totals_segment_demo_balance_resets():
    rows = [
        {
            "row_type": "cashflow", "account": "OANDA DEMO", "asset_class": "fx",
            "symbol": "CASHFLOW", "open_time": "2026-01-01", "close_time": "2026-01-01",
            "cashflow_new_balance": 100.0, "balance_after_trade": 100.0, "currency": "AUD",
        },
        {
            "row_type": "trade", "account": "OANDA DEMO", "asset_class": "fx",
            "symbol": "EURUSD", "open_time": "2026-01-02", "close_time": "2026-01-02",
            "net_profit": -10.0, "balance_after_trade": 90.0, "currency": "AUD",
        },
        {
            "row_type": "trade", "account": "OANDA DEMO", "asset_class": "fx",
            "symbol": "USDJPY", "open_time": "2026-02-01", "close_time": "2026-02-01",
            "net_profit": -1.0, "balance_after_trade": 999.0, "currency": "AUD",
        },
        {
            "row_type": "trade", "account": "OANDA DEMO", "asset_class": "fx",
            "symbol": "GBPUSD", "open_time": "2026-02-02", "close_time": "2026-02-02",
            "net_profit": -9.0, "balance_after_trade": 990.0, "currency": "AUD",
        },
    ]
    balances = [{"account_label": "OANDA DEMO", "balance": 990.0, "currency": "AUD"}]
    stats = _result_percentage_totals_by_market(rows, balances)
    assert stats["fx"]["market_return_pct"] < 0
    account_diag = stats["fx"]["return_diagnostics"][0]
    assert account_diag["reset_count"] == 1
    assert len(account_diag["segments"]) == 2


def test_period_drawdown_uses_balance_segments_after_cashflow_resets():
    rows = [
        {
            "id": "seed", "row_type": "cashflow", "account": "OANDA DEMO",
            "close_time": "2026-01-01", "cashflow_new_balance": 100.0,
        },
        {
            "id": "peak-1", "row_type": "trade", "account": "OANDA DEMO",
            "close_time": "2026-01-02", "analysis_balance_after_trade": 100.0,
            "result_pct": 99.0,
        },
        {
            "id": "trough-1", "row_type": "trade", "account": "OANDA DEMO",
            "close_time": "2026-01-03", "analysis_balance_after_trade": 80.0,
            "result_pct": -99.0,
        },
        {
            "id": "reset", "row_type": "cashflow", "account": "OANDA DEMO",
            "close_time": "2026-01-04", "cashflow_new_balance": 50.0,
        },
        {
            "id": "peak-2", "row_type": "trade", "account": "OANDA DEMO",
            "close_time": "2026-01-05", "analysis_balance_after_trade": 50.0,
            "result_pct": 99.0,
        },
        {
            "id": "trough-2", "row_type": "trade", "account": "OANDA DEMO",
            "close_time": "2026-01-06", "analysis_balance_after_trade": 49.0,
            "result_pct": -99.0,
        },
    ]
    trades = [row for row in rows if row["row_type"] == "trade"]
    metrics = _period_drawdown_metrics(trades, rows)
    assert metrics["drawdown_segments_count"] == 2
    assert metrics["max_drawdown_pct"] == pytest.approx(20.0)
    assert metrics["avg_drawdown_pct"] == pytest.approx(11.0)
    assert metrics["min_drawdown_pct"] == pytest.approx(2.0)
    assert metrics["max_drawdown_detail"]["start_time"] == "2026-01-02"
    assert metrics["max_drawdown_detail"]["end_time"] == "2026-01-03"
    assert metrics["min_drawdown_detail"]["start_time"] == "2026-01-05"
    assert metrics["min_drawdown_detail"]["end_time"] == "2026-01-06"


def test_stats_symbols_and_reports_required_repairs(tmp_path: Path):
    snapshot = sample_snapshot()
    snapshot["balances"].append({
        "account_label": "OANDA DEMO", "balance": 980.0, "currency": "AUD"
    })
    snapshot["items"][0].update({
        "pattern": "Range", "ema": "20", "timeframe": "1H", "commission": 1.25,
        "move_to_break_even_duration": 1800,
        "move_to_profit_duration": 3600,
    })
    snapshot["items"][1].update({
        "pattern": "Breakout", "ema": "50", "timeframe": "4H", "commission": 0.75,
        "move_to_break_even_duration": 2700,
        "move_to_profit_duration": 5400,
    })
    snapshot["items"].append({
        "id": "t3", "row_type": "trade", "symbol": "EURUSD", "asset_class": "fx",
        "side": "SELL", "account": "OANDA DEMO", "open_time": "2026-05-03T00:00:00Z",
        "close_time": "2026-05-03T00:03:00Z", "net_profit": -20.0,
        "result_pct": -0.5, "r_multiple": -0.5, "trade_duration_seconds": 180,
        "analysis_balance_after_trade": 980.0, "pattern": "Range", "ema": "20",
        "timeframe": "4H", "commission": 2.0, "currency": "AUD",
    })
    out = tmp_path / "required-repairs.xlsx"
    build_master_journal_workbook(snapshot, out)
    wb = load_workbook(out)
    for sheet_name, coordinate in (
        (STATS1_SHEET, "B8"),
        (STATS2_SHEET, "A1"),
        (SYMBOLS_SHEET, "A1"),
        ("Trade Log", "A1"),
        ("P&L Calendar", "A1"),
        (REPORT_YEARLY_SHEET, "B1"),
    ):
        assert wb[sheet_name][coordinate].alignment.horizontal == "left"

    stats1 = wb[STATS1_SHEET]
    labels = {str(stats1.cell(row, 1).value or ""): row for row in range(1, stats1.max_row + 1)}
    label_rows = defaultdict(list)
    for row in range(1, stats1.max_row + 1):
        label_rows[str(stats1.cell(row, 1).value or "")].append(row)
    assert "Expectancy %" not in labels
    assert "Avg result %" not in labels
    assert "Avg R" not in labels
    assert stats1["A14"].value == "Percentage expectancy"
    assert stats1["A15"].value == "R expectancy"
    assert labels["Percentage expectancy"] < labels["Winners"]
    winners_section = label_rows["Winners"][0]
    primary_avg_duration = next(row for row in label_rows["Avg duration"] if row < winners_section)
    primary_avg_winning_duration = next(row for row in label_rows["Avg winning trade duration"] if row < winners_section)
    primary_avg_losing_duration = next(row for row in label_rows["Avg losing trade duration"] if row < winners_section)
    primary_max_duration = next(row for row in label_rows["Max duration"] if row < winners_section)
    assert primary_avg_duration + 1 == primary_avg_winning_duration
    assert primary_avg_winning_duration + 1 == primary_avg_losing_duration
    assert primary_avg_losing_duration + 1 == primary_max_duration
    for label in ("Avg winning trade duration", "Avg losing trade duration"):
        cell = stats1.cell(next(row for row in label_rows[label] if row < winners_section), 2)
        assert cell.number_format == "General"
        assert isinstance(cell.value, str)
        assert _parse_duration_text(cell.value) is not None
    assert stats1.cell(labels["Net P/L Percentage"], 2).value == pytest.approx(0.007)
    for label in ("Net P/L Percentage", "Gross percent gain", "Gross percent loss", "Gross IR gain", "Gross IR loss"):
        cell = stats1.cell(labels[label], 2)
        assert cell.alignment.horizontal == "left"
        assert cell.font.bold is False
    losers_section_for_style = next(row for row in label_rows["Losers"] if row < labels["Side"])

    categorical_section_rows = [
        row
        for row in range(1, stats1.max_row + 1)
        if str(stats1.cell(row, 1).value or "").strip() in {"Side", "Patterns", "Timeframe", "Commission"}
    ]

    def is_nested_outcome_label(row: int) -> bool:
        label = str(stats1.cell(row, 1).value or "").strip()
        if label not in {"Winners", "Losers"}:
            return False
        previous_sections = [section_row for section_row in categorical_section_rows if section_row < row]
        if not previous_sections:
            return False
        previous = previous_sections[-1]
        next_sections = [section_row for section_row in categorical_section_rows if section_row > previous]
        end = next_sections[0] if next_sections else stats1.max_row + 1
        return previous < row < end

    for row in range(1, stats1.max_row + 1):
        label_cell = stats1.cell(row, 1)
        if label_cell.value in (None, ""):
            continue
        if is_nested_outcome_label(row):
            assert label_cell.font.bold is False
            assert label_cell.font.italic is True
            assert label_cell.alignment.horizontal == "right"
            continue
        assert label_cell.font.bold is True
        assert _cell_font_rgb(label_cell) == "000000"
    for section in ("Side", "Patterns", "Timeframe"):
        section_row = labels[section]
        winner_row = next(
            row for row in range(section_row + 1, stats1.max_row + 1)
            if str(stats1.cell(row, 1).value or "").strip() == "Winners"
        )
        loser_row = next(
            row for row in range(winner_row + 1, stats1.max_row + 1)
            if str(stats1.cell(row, 1).value or "").strip() == "Losers"
        )
        assert _cell_fill_rgb(stats1.cell(winner_row, 2)) == "C6EFCE"
        assert _cell_fill_rgb(stats1.cell(loser_row, 2)) == "FFC7CE"
        for row in (winner_row, loser_row):
            assert stats1.cell(row, 1).font.bold is False
            assert stats1.cell(row, 1).font.italic is True
            assert stats1.cell(row, 1).alignment.horizontal == "right"
    losers_section = next(
        row for row in range(1, stats1.max_row + 1)
        if stats1.cell(row, 1).value == "Losers" and row < labels["Side"]
    )
    loser_row = losers_section + 1
    assert all(stats1.cell(loser_row, col).alignment.horizontal == "left" for col in (2, 3, 4))
    assert all(
        str(stats1.cell(row, 1).value or "").strip() != "Source"
        for row in range(1, stats1.max_row + 1)
    )
    for label in ("Min stop %", "Max stop %", "Min target %", "Max target %"):
        row = label_rows[label][0]
        value = str(stats1.cell(row, 2).value or "")
        assert " - " in value
        assert re.search(r"[A-Z0-9/]+ 2026-\d{2}-\d{2}$", value)
    extrema_labels = {
        "Min stop %", "Max stop %", "Min target %", "Max target %",
        "Max win %", "Max loss %", "Max R loss", "Max R win",
        "Min duration", "Max duration",
        "Min Move to Break Even", "Max Move to Break Even",
        "Min Move to Profit", "Max Move to Profit",
    }
    for row in range(1, stats1.max_row + 1):
        if str(stats1.cell(row, 1).value or "").strip() not in extrema_labels:
            continue
        for col in (2, 3, 4):
            value = stats1.cell(row, col).value
            if value in (None, ""):
                continue
            assert re.search(r" - [A-Z0-9/]+ 2026-\d{2}-\d{2}$", str(value))
    assert all(
        stats1.row_dimensions[row].height == pytest.approx(14.5)
        for row in range(2, stats1.max_row + 1)
        if any(stats1.cell(row, col).value not in (None, "") for col in range(1, stats1.max_column + 1))
    )
    for label, expected_fx, expected_crypto in (
        ("Min Commission", 1.25, 0.75),
        ("Avg Commission", 1.625, 0.75),
        ("Max Commission", 2.0, 0.75),
        ("Total Commission", 3.25, 0.75),
    ):
        row = labels[label]
        assert stats1.cell(row, 2).value in (None, "")
        assert stats1.cell(row, 3).value == pytest.approx(expected_fx)
        assert stats1.cell(row, 4).value == pytest.approx(expected_crypto)
        assert "AUD" in stats1.cell(row, 3).number_format
        assert "USDT" in stats1.cell(row, 4).number_format
        assert "%" not in str(stats1.cell(row, 3).number_format) + str(stats1.cell(row, 4).number_format)

    assert stats1.cell(labels["Channel"], 2).value == 0
    assert stats1.cell(labels["Range"], 3).value == 2
    one_hour_row = labels["1H"]
    assert stats1.cell(one_hour_row, 2).value == 1
    assert stats1.cell(one_hour_row + 1, 1).value == "Winners"
    assert stats1.cell(one_hour_row + 1, 2).value == 1
    assert stats1.cell(one_hour_row + 2, 1).value == "Losers"
    assert stats1.cell(one_hour_row + 2, 2).value == 0

    trade_log = wb["Trade Log"]
    trade_duration_cell = trade_log.cell(
        TRADE_LOG_DATA_START_ROW,
        _header_col(trade_log, "Trade Duration (DD:HH:MM:SS)"),
    )
    assert trade_duration_cell.number_format == "General"
    assert isinstance(trade_duration_cell.value, str)
    assert _parse_duration_text(trade_duration_cell.value) is not None
    assert "[>=1000000]" not in DURATION_NUMBER_FORMAT
    for row in range(1, stats1.max_row + 1):
        label = str(stats1.cell(row, 1).value or "").lower()
        if "duration" in label or "move to" in label:
            for col in (2, 3, 4):
                if stats1.cell(row, col).value not in (None, ""):
                    cell = stats1.cell(row, col)
                    assert cell.number_format == "General"
                    assert isinstance(cell.value, str)
                    duration_text = str(cell.value).split(" - ", 1)[0]
                    assert not re.search(r"\b(days?|hours?|minutes?|seconds?)\b", duration_text, re.IGNORECASE)
                    assert re.fullmatch(r"(?:\d+D )?(?:\d+H )?(?:\d+M )?\d+S", duration_text)
                    assert _parse_duration_text(duration_text) is not None

    symbols = wb[SYMBOLS_SHEET]
    headers = _instrument_averages_header_map(symbols)
    assert headers["Most Traded Pattern"] == 17
    assert headers["Most Traded EMA"] == 18
    assert headers["Most Profitable Timeframe"] == headers["Most traded timeframe"] + 1
    assert headers["Least Profitable Timeframe"] == headers["Most traded timeframe"] + 2
    timeframe_width = symbols.column_dimensions[
        get_column_letter(headers["Most traded timeframe"])
    ].width
    assert symbols.column_dimensions[
        get_column_letter(headers["Most Profitable Timeframe"])
    ].width >= timeframe_width
    assert symbols.column_dimensions[
        get_column_letter(headers["Least Profitable Timeframe"])
    ].width >= timeframe_width
    assert symbols.cell(3, headers["Most Traded Pattern"]).value == "Range"
    assert symbols.cell(3, headers["Most Traded EMA"]).value == "20"
    assert symbols.cell(3, headers["Most Profitable Timeframe"]).value == "1H"
    assert symbols.cell(3, headers["Least Profitable Timeframe"]).value == "4H"
    for header in (
        "Shortest duration (DD:HH:MM:SS)",
        "Avg duration (DD:HH:MM:SS)",
        "Longest duration (DD:HH:MM:SS)",
        "Avg winning duration (DD:HH:MM:SS)",
        "Avg losing duration (DD:HH:MM:SS)",
    ):
        assert symbols.cell(3, headers[header]).number_format == "General"
    symbol_rows = {
        str(symbols.cell(row, headers["Symbol"]).value or "").strip().upper(): row
        for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
        if str(symbols.cell(row, headers["Symbol"]).value or "").strip()
    }
    eurusd_row = symbol_rows["EURUSD"]
    for header in (
        "Shortest duration (DD:HH:MM:SS)",
        "Avg duration (DD:HH:MM:SS)",
        "Longest duration (DD:HH:MM:SS)",
        "Avg winning duration (DD:HH:MM:SS)",
        "Avg losing duration (DD:HH:MM:SS)",
    ):
        assert _parse_duration_text(symbols.cell(eurusd_row, headers[header]).value) is not None

    stats2 = wb[STATS2_SHEET]
    stats2_values = [
        str(stats2.cell(row, col).value or "")
        for row in range(1, stats2.max_row + 1)
        for col in range(1, stats2.max_column + 1)
    ]
    assert "Instrument leaders" not in stats2_values
    balance_headers = {
        str(stats2.cell(2, col).value or ""): col for col in range(1, stats2.max_column + 1)
    }
    account_rows = {
        str(stats2.cell(row, balance_headers["Account"]).value or ""): row
        for row in range(3, stats2.max_row + 1)
    }
    risk_cell = stats2.cell(account_rows["OANDA DEMO"], balance_headers["Risk of Ruin"])
    assert 0 <= risk_cell.value <= 1
    assert risk_cell.number_format == "0.00%"
    assert risk_cell.comment and "Balsara" in risk_cell.comment.text

    for sheet_name, period_header in ((REPORT_YEARLY_SHEET, 2026), ("2026", "May")):
        report = wb[sheet_name]
        report_rows = {
            str(report.cell(row, 1).value or ""): row for row in range(1, report.max_row + 1)
        }
        report_label_rows = defaultdict(list)
        for row in range(1, report.max_row + 1):
            report_label_rows[str(report.cell(row, 1).value or "")].append(row)
        assert "Avg result %" not in report_rows
        assert "Avg R" not in report_rows
        for label in ("Percentage expectancy", "R expectancy", "Gross percent gain", "Gross percent loss", "Gross IR gain", "Gross IR loss"):
            assert label in report_rows
        assert report_rows["Min drawdown"] == report_rows["Avg drawdown"] + 1
        period_col = next(
            col for col in range(2, report.max_column + 1)
            if report.cell(1, col).value == period_header
        )
        assert all(
            str(report.cell(row, 1).value or "").strip() != "Source"
            for row in range(1, report.max_row + 1)
        )
        for label in ("Min stop %", "Max stop %", "Min target %", "Max target %"):
            row = report_label_rows[label][0]
            value = str(report.cell(row, period_col).value or "")
            assert " - " in value
            assert re.search(r"[A-Z0-9/]+ 2026-\d{2}-\d{2}$", value)
        report_extrema_labels = {
            "Min stop %", "Max stop %", "Min target %", "Max target %",
            "Max win %", "Max loss %", "Max R loss", "Max R win",
            "Shortest (DD:HH:MM:SS)", "Longest (DD:HH:MM:SS)",
            "Winners min duration", "Winners max duration",
            "Losers min duration", "Losers max duration",
            "Min duration", "Max duration",
            "Min Move to Break Even", "Max Move to Break Even",
            "Min Move to Profit", "Max Move to Profit",
            "Winners min stop %", "Winners max stop %",
            "Winners min target %", "Winners max target %",
            "Losers min stop %", "Losers max stop %",
            "Losers min target %", "Losers max target %",
        }
        for row in range(2, report.max_row + 1):
            if str(report.cell(row, 1).value or "").strip() not in report_extrema_labels:
                continue
            value = report.cell(row, period_col).value
            if value not in (None, ""):
                assert re.search(r" - [A-Z0-9/]+ 2026-\d{2}-\d{2}$", str(value))
        assert all(
            report.row_dimensions[row].height == pytest.approx(14.5)
            for row in range(2, report.max_row + 1)
            if any(report.cell(row, col).value not in (None, "") for col in range(1, report.max_column + 1))
        )
        total_commission = report.cell(report_rows["Total Commission"], period_col)
        assert "AUD 3.25" in str(total_commission.value)
        assert "USDT 0.75" in str(total_commission.value)
        duration_row = next(
            row for label, row in report_rows.items() if "DD:HH:MM:SS" in label
        )
        duration_cell = report.cell(duration_row, period_col)
        assert duration_cell.number_format == "General"
        assert isinstance(duration_cell.value, str)
        duration_text = duration_cell.value.split(" - ", 1)[0]
        assert not re.search(r"\b(days?|hours?|minutes?|seconds?)\b", duration_text, re.IGNORECASE)
        assert re.fullmatch(r"(?:\d+D )?(?:\d+H )?(?:\d+M )?\d+S", duration_text)
        assert _parse_duration_text(duration_text) is not None
    wb.close()


def test_generated_extrema_values_include_source_on_every_statistics_report_sheet(
    tmp_path: Path,
):
    snapshot = sample_snapshot()
    output = tmp_path / "extrema-source-contract.xlsx"
    build_master_journal_workbook(snapshot, output)
    wb = load_workbook(output)
    source_suffix = re.compile(r" - [A-Z0-9/]+ \d{4}-\d{2}-\d{2}$")
    stats1_extrema = {
        "Min stop %",
        "Max stop %",
        "Min target %",
        "Max target %",
        "Max win %",
        "Max loss %",
        "Max R loss",
        "Max R win",
        "Min duration",
        "Max duration",
        "Min Move to Break Even",
        "Max Move to Break Even",
        "Min Move to Profit",
        "Max Move to Profit",
    }
    report_extrema = {
        "Min stop %",
        "Max stop %",
        "Min target %",
        "Max target %",
        "Max win %",
        "Max loss %",
        "Max R loss",
        "Max R win",
        "Shortest (DD:HH:MM:SS)",
        "Longest (DD:HH:MM:SS)",
        "Winners min duration",
        "Winners max duration",
        "Losers min duration",
        "Losers max duration",
        "Min duration",
        "Max duration",
        "Min Move to Break Even",
        "Max Move to Break Even",
        "Min Move to Profit",
        "Max Move to Profit",
        "Winners min stop %",
        "Winners max stop %",
        "Winners min target %",
        "Winners max target %",
        "Losers min stop %",
        "Losers max stop %",
        "Losers min target %",
        "Losers max target %",
    }
    populated_by_sheet = {}
    for sheet_name in [
        STATS1_SHEET,
        REPORT_YEARLY_SHEET,
        *[name for name in wb.sheetnames if name.isdigit()],
    ]:
        ws = wb[sheet_name]
        labels = stats1_extrema if sheet_name == STATS1_SHEET else report_extrema
        populated = 0
        for row in range(2, ws.max_row + 1):
            if str(ws.cell(row, 1).value or "").strip() not in labels:
                continue
            for col in range(2, ws.max_column + 1):
                value = ws.cell(row, col).value
                if value in (None, ""):
                    continue
                populated += 1
                assert source_suffix.search(str(value)), (
                    sheet_name,
                    ws.cell(row, col).coordinate,
                    value,
                )
        populated_by_sheet[sheet_name] = populated
    assert populated_by_sheet[STATS1_SHEET] > 0
    assert populated_by_sheet[REPORT_YEARLY_SHEET] > 0
    assert any(
        count > 0
        for sheet_name, count in populated_by_sheet.items()
        if sheet_name.isdigit()
    )
    wb.close()


def test_report_profit_rows_are_linear_percentages(tmp_path: Path):
    snapshot = sample_snapshot()
    out = tmp_path / "report-percentages.xlsx"
    build_master_journal_workbook(snapshot, out)
    yearly = load_workbook(out)[REPORT_YEARLY_SHEET]
    rows = {str(yearly.cell(row, 1).value): row for row in range(2, yearly.max_row + 1)}
    year_col = next(
        col for col in range(2, yearly.max_column + 1)
        if yearly.cell(1, col).value == 2026
    )
    assert yearly.cell(rows["Net P/L"], year_col).value == pytest.approx(0.012)
    assert yearly.cell(rows["Gross percent gain"], year_col).value == pytest.approx(0.023)
    assert yearly.cell(rows["Gross percent loss"], year_col).value == pytest.approx(0.011)
    assert yearly.cell(rows["Gross IR gain"], year_col).value == pytest.approx(1.2)
    assert yearly.cell(rows["Gross IR loss"], year_col).value == pytest.approx(0.8)
    for label in ("Net P/L", "Gross percent gain", "Gross percent loss"):
        assert yearly.cell(rows[label], year_col).number_format == "0.00%"
    for label in ("Gross IR gain", "Gross IR loss"):
        assert yearly.cell(rows[label], year_col).number_format == '0.000"R"'


def test_incremental_workbook_updates_existing_row_in_place_and_preserves_presentation(
    tmp_path: Path,
):
    path = tmp_path / "incremental-existing.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    target_row = _trade_log_row_by_id(ws, "t1")
    other_row = _trade_log_row_by_id(ws, "t2")
    net_col = _header_col(ws, "Net P/L")
    symbol_col = _header_col(ws, "Symbol")
    authored_border = Border(
        left=Side(style="double", color="FF123456"),
        right=Side(style="thick", color="FF654321"),
    )
    ws.cell(target_row, net_col).border = authored_border
    ws.cell(target_row, symbol_col).comment = Comment("keep comment", "Trader")
    ws.cell(target_row, symbol_col).hyperlink = "https://example.com/keep-link"
    ws.row_dimensions[target_row].height = 31.25
    other_values = tuple(
        ws.cell(other_row, col).value for col in range(1, len(TRADE_LOG_HEADERS) + 1)
    )
    other_styles = tuple(
        tuple(ws.cell(other_row, col)._style)
        for col in range(1, len(TRADE_LOG_HEADERS) + 1)
    )
    wb.save(path)
    wb.close()

    changed = dict(snapshot["items"][0])
    changed.update(
        {
            "commission": 0.9608,
            "net_profit": 17.4233,
            "balance_after_trade": 1234.56,
            "currency": "AUD",
        }
    )
    result = update_master_journal_workbook_incremental(
        path,
        [changed],
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    assert result["inserted_row_ids"] == []
    assert result["updated_row_ids"] == ["t1"]
    assert result["affected_row_numbers"] == [target_row]
    wb = load_workbook(path)
    try:
        ws = wb["Trade Log"]
        assert _trade_log_row_by_id(ws, "t1") == target_row
        assert ws.cell(target_row, _header_col(ws, "Commission")).value == pytest.approx(0.9608)
        assert ws.cell(target_row, net_col).value == pytest.approx(17.4233)
        assert ws.cell(target_row, _header_col(ws, "Balance After")).value == pytest.approx(1234.56)
        assert _border_signature(ws.cell(target_row, net_col)) == _border_signature(
            type("Cell", (), {"border": authored_border})()
        )
        symbol_cell = ws.cell(target_row, symbol_col)
        assert symbol_cell.comment and symbol_cell.comment.text == "keep comment"
        assert symbol_cell.hyperlink and symbol_cell.hyperlink.target == "https://example.com/keep-link"
        assert ws.row_dimensions[target_row].height == pytest.approx(31.25)
        assert tuple(
            ws.cell(other_row, col).value for col in range(1, len(TRADE_LOG_HEADERS) + 1)
        ) == other_values
        assert tuple(
            tuple(ws.cell(other_row, col)._style)
            for col in range(1, len(TRADE_LOG_HEADERS) + 1)
        ) == other_styles
    finally:
        wb.close()


def test_incremental_workbook_preserves_authored_cf_in_generated_row_rule_bucket(
    tmp_path: Path,
):
    path = tmp_path / "incremental-authored-conditional-formatting.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    expected_range = (
        f"A{TRADE_LOG_DATA_START_ROW}:"
        f"{get_column_letter(len(TRADE_LOG_HEADERS))}{ws.max_row}"
    )
    ws.conditional_formatting.add(
        expected_range,
        FormulaRule(
            formula=[f"LEN($B{TRADE_LOG_DATA_START_ROW})>0"],
            fill=PatternFill("solid", fgColor="FFF2CC"),
        ),
    )
    wb.save(path)
    wb.close()

    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233
    result = update_master_journal_workbook_incremental(
        path,
        [changed],
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    wb = load_workbook(path)
    try:
        ws = wb["Trade Log"]
        row_type_letter = get_column_letter(_header_col(ws, "Row Type"))
        net_pl_letter = get_column_letter(_header_col(ws, "Net P/L"))
        rules = [
            detail
            for detail in _cf_rule_details(ws)
            if detail[0] == expected_range
        ]
        formulas = [tuple(detail[1]) for detail in rules]
        assert formulas.count((f"LEN($B{TRADE_LOG_DATA_START_ROW})>0",)) == 1
        assert [
            detail[2]
            for detail in rules
            if tuple(detail[1]) == (f"LEN($B{TRADE_LOG_DATA_START_ROW})>0",)
        ] == ["FFF2CC"]
        assert formulas.count(
            (
                f'AND(${row_type_letter}{TRADE_LOG_DATA_START_ROW}="trade",'
                f'${net_pl_letter}{TRADE_LOG_DATA_START_ROW}>0)',
            )
        ) == 1
        assert formulas.count(
            (
                f'AND(${row_type_letter}{TRADE_LOG_DATA_START_ROW}="trade",'
                f'${net_pl_letter}{TRADE_LOG_DATA_START_ROW}<0)',
            )
        ) == 1
        assert len(rules) == 3
    finally:
        wb.close()


def test_incremental_workbook_preserves_safe_authored_formula_cache_and_stats(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "incremental-authored-formula-cache.xlsx"
    snapshot = sample_snapshot()
    snapshot["items"][1]["exit_price"] = 59998.77
    build_master_journal_workbook(snapshot, path)
    _add_test_chart_with_blank_axis_text(path)
    source_wb = load_workbook(path, data_only=False)
    source_ws = source_wb["Trade Log"]
    formula_row = _trade_log_row_by_id(source_ws, "t2")
    entry_letter = get_column_letter(_header_col(source_ws, "Entry Price"))
    exit_letter = get_column_letter(_header_col(source_ws, "Exit Price"))
    source_wb.close()
    formula = (
        f"=ROUND(ABS({exit_letter}{formula_row}-{entry_letter}{formula_row}),2)"
    )
    formula_coordinate = _install_trade_log_formula_cache(
        path,
        "t2",
        "Commission",
        formula,
        1.23,
    )
    calculation_signature = mjw._workbook_calculation_signature(path)
    assert dict(calculation_signature)["calcMode"] == "auto"
    assert dict(calculation_signature)["fullCalcOnLoad"] == "1"
    chart_parts = _chart_ooxml_parts(path)
    chart_relationships = _chart_relationship_signature(path)
    assert chart_parts
    cached_before = load_workbook(path, data_only=True)
    try:
        assert cached_before["Trade Log"][formula_coordinate].value == pytest.approx(1.23)
    finally:
        cached_before.close()

    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233
    result = update_master_journal_workbook_incremental(
        path,
        [changed],
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    assert result["diagnostics"]["trade_log_formula_caches_transplanted"] == 1
    assert result["diagnostics"]["trade_log_formula_cache_candidate_verified"] is True
    assert result["diagnostics"]["trade_log_authored_formula_cells_checked"] == 1
    assert result["diagnostics"]["chart_ooxml_parts_verified"] == len(chart_parts)
    assert result["diagnostics"]["candidate_ooxml_rewritten_once"] is True
    assert mjw._workbook_calculation_signature(path) == calculation_signature
    assert _chart_ooxml_parts(path) == chart_parts
    assert _chart_relationship_signature(path) == chart_relationships
    formula_wb = load_workbook(path, data_only=False)
    cached_wb = load_workbook(path, data_only=True)
    try:
        assert formula_wb["Trade Log"][formula_coordinate].value == formula
        assert cached_wb["Trade Log"][formula_coordinate].value == pytest.approx(1.23)
    finally:
        formula_wb.close()
        cached_wb.close()
    parsed = read_master_journal_source(path)
    parsed_t2 = next(item for item in parsed["items"] if item["id"] == "t2")
    assert parsed_t2["commission"] == pytest.approx(1.23)
    extended = mjw._dashboard_extended_metrics(parsed["items"], {})
    assert extended["overall"]["total_commission"] == pytest.approx(1.23)


def test_preservation_mode_moves_and_preserves_safe_authored_formula_cache(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "preservation-authored-formula-cache.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    _add_test_chart_with_blank_axis_text(path)
    formula = "=ROUND(2.499,1)"
    source_coordinate = _install_trade_log_formula_cache(
        path,
        "t2",
        "Commission",
        formula,
        2.5,
    )
    calculation_signature = mjw._workbook_calculation_signature(path)
    assert dict(calculation_signature)["calcMode"] == "auto"
    assert dict(calculation_signature)["fullCalcOnLoad"] == "1"
    chart_parts = _chart_ooxml_parts(path)
    chart_relationships = _chart_relationship_signature(path)
    assert chart_parts
    snapshot["items"] = list(reversed(snapshot["items"]))

    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
    )

    assert result["ok"] is True
    assert result["diagnostics"]["trade_log_formula_caches_transplanted"] == 1
    assert result["diagnostics"]["trade_log_formula_cache_candidate_verified"] is True
    assert result["diagnostics"]["candidate_ooxml_rewritten_once"] is True
    candidate = Path(result["candidate_path"])
    assert mjw._workbook_calculation_signature(candidate) == calculation_signature
    assert _chart_ooxml_parts(candidate) == chart_parts
    assert _chart_relationship_signature(candidate) == chart_relationships
    candidate.replace(path)
    formula_wb = load_workbook(path, data_only=False)
    cached_wb = load_workbook(path, data_only=True)
    try:
        formula_ws = formula_wb["Trade Log"]
        moved_row = _trade_log_row_by_id(formula_ws, "t2")
        moved_coordinate = formula_ws.cell(
            moved_row, _header_col(formula_ws, "Commission")
        ).coordinate
        assert moved_coordinate != source_coordinate
        assert formula_ws[moved_coordinate].value == formula
        assert cached_wb["Trade Log"][moved_coordinate].value == pytest.approx(2.5)
    finally:
        formula_wb.close()
        cached_wb.close()
    parsed = read_master_journal_source(path)
    parsed_t2 = next(item for item in parsed["items"] if item["id"] == "t2")
    assert parsed_t2["commission"] == pytest.approx(2.5)


def test_incremental_workbook_preserves_exact_chart_ooxml_parts(
    tmp_path: Path,
):
    path = tmp_path / "incremental-chart-ooxml.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    _add_test_chart_with_blank_axis_text(path)
    chart_parts = _chart_ooxml_parts(path)
    chart_relationships = _chart_relationship_signature(path)
    assert chart_parts
    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233

    result = update_master_journal_workbook_incremental(
        path,
        [changed],
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    diagnostics = result["diagnostics"]
    assert diagnostics["chart_ooxml_parts_verified"] == len(chart_parts)
    assert diagnostics["chart_ooxml_parts_restored"] >= 1
    assert diagnostics["chart_relationships_verified"] == len(chart_relationships)
    assert diagnostics["candidate_ooxml_rewritten_once"] is True
    assert _chart_ooxml_parts(path) == chart_parts
    assert _chart_relationship_signature(path) == chart_relationships


def test_preservation_mode_does_not_transplant_stale_formula_cache(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "preservation-stale-formula-cache.xlsx"
    snapshot = sample_snapshot()
    snapshot["items"][1]["exit_price"] = 59998.77
    build_master_journal_workbook(snapshot, path)
    source_wb = load_workbook(path, data_only=False)
    source_ws = source_wb["Trade Log"]
    formula_row = _trade_log_row_by_id(source_ws, "t2")
    entry_letter = get_column_letter(_header_col(source_ws, "Entry Price"))
    exit_letter = get_column_letter(_header_col(source_ws, "Exit Price"))
    source_wb.close()
    formula = (
        f"=ROUND(ABS({exit_letter}{formula_row}-{entry_letter}{formula_row}),2)"
    )
    formula_coordinate = _install_trade_log_formula_cache(
        path,
        "t2",
        "Commission",
        formula,
        1.23,
    )
    calculation_signature = mjw._workbook_calculation_signature(path)
    snapshot["items"][1]["exit_price"] = 59990.0

    result = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
    )

    assert result["ok"] is True
    diagnostics = result["diagnostics"]
    assert diagnostics["trade_log_formula_cache_source_cells"] == 1
    assert diagnostics["trade_log_formula_cache_planned_cells"] == 0
    assert diagnostics["trade_log_formula_cache_skipped_cells"] == 1
    assert diagnostics["trade_log_formula_caches_transplanted"] == 0
    assert diagnostics["trade_log_formula_cache_skipped"][0]["reason"] == (
        "formula dependency values changed"
    )
    candidate = Path(result["candidate_path"])
    assert mjw._workbook_calculation_signature(candidate) == calculation_signature
    formula_wb = load_workbook(candidate, data_only=False)
    cached_wb = load_workbook(candidate, data_only=True)
    try:
        assert formula_wb["Trade Log"][formula_coordinate].value == formula
        assert cached_wb["Trade Log"][formula_coordinate].value is None
    finally:
        formula_wb.close()
        cached_wb.close()


def test_incremental_workbook_rejects_cached_formula_depending_on_changed_row(
    tmp_path: Path,
):
    path = tmp_path / "incremental-stale-formula-cache.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path, data_only=False)
    ws = wb["Trade Log"]
    changed_row = _trade_log_row_by_id(ws, "t1")
    net_pl_letter = get_column_letter(_header_col(ws, "Net P/L"))
    wb.close()
    _install_trade_log_formula_cache(
        path,
        "t2",
        "Commission",
        f"={net_pl_letter}{changed_row}",
        120.5,
    )
    before = path.read_bytes()
    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match="would invalidate the cached result",
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [changed])

    assert exc_info.value.unsafe_full_rebuild is True
    assert path.read_bytes() == before


def test_incremental_workbook_rejects_unproven_cached_formula_dependency(
    tmp_path: Path,
):
    path = tmp_path / "incremental-unproven-formula-cache.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    _install_trade_log_formula_cache(
        path,
        "t2",
        "Commission",
        "=NOW()",
        45678.25,
    )
    before = path.read_bytes()
    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match="cannot prove cached formula safety",
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [changed])

    assert exc_info.value.unsafe_full_rebuild is True
    assert path.read_bytes() == before


def test_incremental_and_preservation_reject_cached_array_formula_atomically(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "cached-array-formula.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    formula_coordinate = _install_trade_log_array_formula_cache(
        path,
        "t2",
        "Commission",
        "=1+1",
        2,
    )
    cached_wb = load_workbook(path, data_only=True)
    formula_wb = load_workbook(path, data_only=False)
    try:
        assert cached_wb["Trade Log"][formula_coordinate].value == 2
        formula_cell = formula_wb["Trade Log"][formula_coordinate]
        assert isinstance(formula_cell.value, ArrayFormula)
        assert formula_cell.value.text == "=1+1"
        assert any(
            sheet_name == "Trade Log" and coordinate == formula_coordinate
            for sheet_name, coordinate, _value
            in mjw._incremental_formula_signature(formula_wb)
        )
    finally:
        cached_wb.close()
        formula_wb.close()
    before = path.read_bytes()
    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 17.4233

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match="non-plain formula representation 'array'",
    ) as incremental_error:
        update_master_journal_workbook_incremental(path, [changed])

    assert incremental_error.value.unsafe_full_rebuild is True
    assert path.read_bytes() == before
    with pytest.raises(
        RuntimeError,
        match="Preservation-mode.*non-plain formula representation 'array'",
    ):
        update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
        )
    assert path.read_bytes() == before


def test_incremental_workbook_appends_without_shifting_and_extends_generated_ranges(
    tmp_path: Path,
):
    from openpyxl.workbook.defined_name import DefinedName

    path = tmp_path / "incremental-append.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    adjacent_row = _trade_log_row_by_id(ws, "t2")
    symbol_col = _header_col(ws, "Symbol")
    net_col = _header_col(ws, "Net P/L")
    ws.cell(adjacent_row, symbol_col).comment = Comment("do not clone", "Trader")
    ws.cell(adjacent_row, symbol_col).hyperlink = "https://example.com/do-not-clone"
    adjacent_border = Border(bottom=Side(style="double", color="FFABCDEF"))
    ws.cell(adjacent_row, net_col).border = adjacent_border
    authored_validation = DataValidation(
        type="custom", formula1="LEN(B4)>0", allow_blank=True
    )
    ws.add_data_validation(authored_validation)
    authored_validation.add("B4:B100")
    wb[STATS1_SHEET]["Z250"] = "=1+1"
    wb.defined_names.add(
        DefinedName("KEEP_INCREMENTAL_NAME", attr_text="'STATS1'!$Z$250")
    )
    before_rows = {
        row_id: _trade_log_row_by_id(ws, row_id) for row_id in ("t1", "t2")
    }
    wb.save(path)
    wb.close()
    before_charts = _chart_formula_signature(path)

    appended = dict(snapshot["items"][0])
    appended.update(
        {
            "id": "t3",
            "open_time": "2026-05-03T00:00:00Z",
            "close_time": "2026-05-03T01:00:00Z",
            "commission": 0.5,
            "net_profit": -7.0,
            "result_pct": -0.25,
            "r_multiple": -0.2,
            "balance_after_trade": 1010.0,
            "currency": "AUD",
        }
    )
    result = update_master_journal_workbook_incremental(
        path,
        [appended],
        expected_survivor_row_ids=["t1", "t2", "t3"],
    )

    assert result["inserted_row_ids"] == ["t3"]
    wb = load_workbook(path)
    try:
        ws = wb["Trade Log"]
        assert {_id: _trade_log_row_by_id(ws, _id) for _id in ("t1", "t2")} == before_rows
        appended_row = _trade_log_row_by_id(ws, "t3")
        assert appended_row == adjacent_row + 1
        assert _border_signature(ws.cell(appended_row, net_col)) == _border_signature(
            type("Cell", (), {"border": adjacent_border})()
        )
        assert ws.cell(appended_row, symbol_col).comment is None
        assert ws.cell(appended_row, symbol_col).hyperlink is None
        assert _cell_fill_rgb(ws.cell(appended_row, 1)) == LOSS_FILL
        expected_range = f"A4:{get_column_letter(len(TRADE_LOG_HEADERS))}{appended_row}"
        row_rules = [detail for detail in _cf_rule_details(ws) if detail[0] == expected_range]
        assert len(row_rules) == 2
        assert ws.auto_filter.ref == f"A3:{get_column_letter(len(TRADE_LOG_HEADERS))}{appended_row}"
        generated_ranges = [
            item
            for validation in ws.data_validations.dataValidation
            if validation.type == "list"
            for item in validation.sqref.ranges
        ]
        assert generated_ranges
        assert all(item.max_row >= appended_row for item in generated_ranges)
        custom_validations = [
            validation
            for validation in ws.data_validations.dataValidation
            if validation.type == "custom"
        ]
        assert len(custom_validations) == 1
        assert str(custom_validations[0].sqref) == "B4:B100"
        assert wb[STATS1_SHEET]["Z250"].value == "=1+1"
        assert wb.defined_names["KEEP_INCREMENTAL_NAME"].attr_text == "'STATS1'!$Z$250"
    finally:
        wb.close()
    assert _chart_formula_signature(path) == before_charts


def test_incremental_workbook_updates_oanda_balance_metadata_without_derived_cells(
    tmp_path: Path,
):
    from tools.master_journal_workbook import _read_account_balance_source_metadata

    path = tmp_path / "incremental-balance.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append(
        {
            "account_label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
            "as_of": "2026-05-01T00:00:00",
            "balance_source": "trade_timeline",
        }
    )
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    stats2 = wb[STATS2_SHEET]
    headers = {
        str(stats2.cell(2, col).value or ""): col
        for col in range(1, stats2.max_column + 1)
    }
    account_row = next(
        row
        for row in range(3, stats2.max_row + 1)
        if stats2.cell(row, headers["Account"]).value == "OANDA DEMO"
    )
    risk_before = stats2.cell(account_row, headers["Risk of Ruin"]).value
    net_pct_before = stats2.cell(account_row, headers["Net P/L Percentage"]).value
    wb.close()

    changed = dict(snapshot["items"][0])
    result = update_master_journal_workbook_incremental(
        path,
        [changed],
        account_balance={
            "account_label": "OANDA DEMO",
            "balance": 4321.25,
            "currency": "AUD",
            "as_of": "2026-08-02T12:34:56Z",
            "balance_source": "oanda_transaction_export_balance",
        },
        expected_survivor_row_ids=["t1", "t2"],
    )
    assert result["account_balance_updated"] is True
    verified_balance = result["diagnostics"]["verified_account_balance"]
    assert verified_balance["account_label"] == "OANDA DEMO"
    assert verified_balance["balance"] == pytest.approx(4321.25)
    assert verified_balance["currency"] == "AUD"
    assert verified_balance["as_of"] == "2026-08-02T12:34:56Z"
    assert verified_balance["source"] == "oanda_transaction_export_balance"
    assert verified_balance["provenance_defined_name"]
    wb = load_workbook(path)
    try:
        stats2 = wb[STATS2_SHEET]
        assert stats2.cell(account_row, headers["Balance"]).value == pytest.approx(4321.25)
        assert stats2.cell(account_row, headers["Currency"]).value == "AUD"
        refreshed_headers = {
            str(stats2.cell(2, col).value or ""): col
            for col in range(1, stats2.max_column + 1)
        }
        assert "As Of" not in refreshed_headers
        assert stats2.cell(account_row, headers["Risk of Ruin"]).value == risk_before
        assert stats2.cell(account_row, headers["Net P/L Percentage"]).value == net_pct_before
        metadata = _read_account_balance_source_metadata(wb, "OANDA DEMO")
        assert metadata == {
            "source": "oanda_transaction_export_balance",
            "timeline_as_of": "2026-08-02T12:34:56",
        }
    finally:
        wb.close()


def test_incremental_workbook_balance_only_preserves_trade_log_and_workbook_structures(
    tmp_path: Path,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "incremental-balance-only.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append(
        {
            "account_label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
            "as_of": "2026-05-01T00:00:00",
            "balance_source": "trade_timeline",
        }
    )
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    trade_log = wb["Trade Log"]
    last_trade_row = max(
        _trade_log_row_by_id(trade_log, row_id) for row_id in ("t1", "t2")
    )
    trade_log.auto_filter.ref = (
        f"A{TRADE_LOG_FILTER_HEADER_ROW}:"
        f"{get_column_letter(len(TRADE_LOG_HEADERS))}{last_trade_row - 1}"
    )
    authored_validation = DataValidation(
        type="custom", formula1="LEN(B4)>0", allow_blank=True
    )
    trade_log.add_data_validation(authored_validation)
    authored_validation.add("B4:B100")
    trade_log.cell(last_trade_row, _header_col(trade_log, "Symbol")).comment = Comment(
        "preserve balance-only comment", "Trader"
    )
    wb[STATS1_SHEET]["Z250"] = "=1+1"
    wb.save(path)
    wb.close()

    balance_name = mjw._account_balance_source_defined_name("OANDA DEMO")
    wb = load_workbook(path, data_only=False, keep_links=False)
    before_trade_log = mjw._incremental_trade_log_preservation_signature(
        wb["Trade Log"]
    )
    before_formulas = mjw._incremental_formula_signature(wb)
    before_names = mjw._incremental_defined_name_signature(
        wb, excluded_names={balance_name}
    )
    before_structures = mjw._incremental_structural_signature(wb)
    wb.close()
    before_chart_formulas = _chart_formula_signature(path)

    result = update_master_journal_workbook_incremental(
        path,
        [],
        account_balance={
            "account_label": "OANDA DEMO",
            "balance": 4321.25,
            "currency": "AUD",
            "as_of": "2026-08-02T12:34:56Z",
            "balance_source": "oanda_transaction_export_balance",
        },
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    assert result["inserted_row_ids"] == []
    assert result["updated_row_ids"] == []
    assert result["affected_row_ids"] == []
    assert result["affected_row_numbers"] == []
    assert result["account_balance_updated"] is True
    assert result["diagnostics"]["trade_log_row_ids_verified"] == 2
    assert result["diagnostics"]["verified_account_balance"]["balance"] == pytest.approx(
        4321.25
    )

    wb = load_workbook(path, data_only=False, keep_links=False)
    try:
        assert (
            mjw._incremental_trade_log_preservation_signature(wb["Trade Log"])
            == before_trade_log
        )
        assert mjw._incremental_formula_signature(wb) == before_formulas
        assert mjw._incremental_defined_name_signature(
            wb, excluded_names={balance_name}
        ) == before_names
        assert mjw._incremental_structural_signature(wb) == before_structures
    finally:
        wb.close()
    assert _chart_formula_signature(path) == before_chart_formulas


def _inject_trade_log_default_blank_cell(path: Path, coordinate: str) -> None:
    """Create an explicit OOXML default blank that openpyxl may elide on save."""
    rewritten = path.with_name(f".{path.stem}.sparse{path.suffix}")
    with zipfile.ZipFile(path, "r") as source_package:
        trade_log_part = mjw._worksheet_ooxml_part_name(source_package, "Trade Log")
        payloads = {
            info.filename: (info, source_package.read(info.filename))
            for info in source_package.infolist()
        }
    root = ET.fromstring(payloads[trade_log_part][1])
    sheet_data = root.find(f"{{{_SPREADSHEETML_NAMESPACE}}}sheetData")
    assert sheet_data is not None
    row_number, _ = coordinate_to_tuple(coordinate)
    row = ET.SubElement(sheet_data, f"{{{_SPREADSHEETML_NAMESPACE}}}row", {"r": str(row_number)})
    ET.SubElement(row, f"{{{_SPREADSHEETML_NAMESPACE}}}c", {"r": coordinate})
    payloads[trade_log_part] = (
        payloads[trade_log_part][0],
        ET.tostring(root, encoding="utf-8", xml_declaration=True),
    )
    with zipfile.ZipFile(rewritten, "w", zipfile.ZIP_DEFLATED) as target_package:
        for info, payload in payloads.values():
            target_package.writestr(info, payload)
    rewritten.replace(path)


@pytest.fixture(scope="module")
def balance_only_incremental_template(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("balance-only-template") / "template.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append(
        {
            "account_label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
            "as_of": "2026-05-01T00:00:00",
            "balance_source": "trade_timeline",
        }
    )
    build_master_journal_workbook(snapshot, path)
    return path


def _build_balance_only_incremental_fixture(
    path: Path, template_path: Path
) -> None:
    shutil.copy2(template_path, path)
    workbook = load_workbook(path)
    try:
        trade_log = workbook["Trade Log"]
        row_number = _trade_log_row_by_id(trade_log, "t1")
        symbol_cell = trade_log.cell(row_number, _header_col(trade_log, "Symbol"))
        symbol_cell.comment = Comment("must survive balance-only update", "Tester")
        symbol_cell.fill = PatternFill("solid", fgColor="FFF4CCCC")
        workbook.save(path)
    finally:
        workbook.close()


def _oanda_demo_balance_update() -> dict[str, object]:
    return {
        "account_label": "OANDA DEMO",
        "balance": 1517.94,
        "currency": "AUD",
        "as_of": "2026-08-02T12:34:56Z",
        "balance_source": "oanda_transaction_export_balance",
    }


def test_balance_only_incremental_preserves_sparse_trade_log_roundtrip(
    monkeypatch, tmp_path: Path, balance_only_incremental_template: Path
):
    path = tmp_path / "balance-only-sparse.xlsx"
    sparse_coordinate = f"{get_column_letter(len(TRADE_LOG_HEADERS))}100"
    _build_balance_only_incremental_fixture(path, balance_only_incremental_template)
    _inject_trade_log_default_blank_cell(path, sparse_coordinate)
    monkeypatch.setattr(
        mjw, "assign_trade_numbers_and_create_folders", lambda *_args, **_kwargs: {}
    )
    workbook = load_workbook(path, data_only=False, keep_links=False)
    try:
        trade_log = workbook["Trade Log"]
        before = mjw._incremental_trade_log_preservation_signature(trade_log)
        row_number = _trade_log_row_by_id(trade_log, "t1")
        symbol_cell = trade_log.cell(row_number, _header_col(trade_log, "Symbol"))
        expected_symbol = symbol_cell.value
        expected_comment = (symbol_cell.comment.text, symbol_cell.comment.author)
        expected_fill = symbol_cell.fill.fgColor.rgb
    finally:
        workbook.close()

    original_preserve = mjw._preserve_candidate_ooxml

    def elide_default_blank(candidate, *args, **kwargs):
        result = original_preserve(candidate, *args, **kwargs)
        workbook = load_workbook(candidate, data_only=False, keep_links=False)
        try:
            workbook["Trade Log"]._cells.pop(
                coordinate_to_tuple(sparse_coordinate), None
            )
            workbook.save(candidate)
        finally:
            workbook.close()
        return result

    monkeypatch.setattr(mjw, "_preserve_candidate_ooxml", elide_default_blank)

    result = update_master_journal_workbook_incremental(
        path,
        [],
        account_balance=_oanda_demo_balance_update(),
        expected_survivor_row_ids=["t1", "t2"],
    )

    assert result["ok"] is True
    verified_balance = result["diagnostics"]["verified_account_balance"]
    assert verified_balance["account_label"] == "OANDA DEMO"
    assert verified_balance["balance"] == pytest.approx(1517.94)
    assert verified_balance["currency"] == "AUD"
    assert verified_balance["as_of"] == "2026-08-02T12:34:56Z"
    assert verified_balance["source"] == "oanda_transaction_export_balance"
    workbook = load_workbook(path, data_only=False, keep_links=False)
    try:
        trade_log = workbook["Trade Log"]
        assert mjw._incremental_trade_log_preservation_signature(trade_log) == before
        row_number = _trade_log_row_by_id(trade_log, "t1")
        symbol_cell = trade_log.cell(row_number, _header_col(trade_log, "Symbol"))
        assert symbol_cell.value == expected_symbol
        assert (symbol_cell.comment.text, symbol_cell.comment.author) == expected_comment
        assert symbol_cell.fill.fgColor.rgb == expected_fill
        assert mjw._read_account_balance_source_metadata(workbook, "OANDA DEMO") == {
            "source": "oanda_transaction_export_balance",
            "timeline_as_of": "2026-08-02T12:34:56",
        }
    finally:
        workbook.close()


def _assert_balance_only_incremental_rejects_candidate_trade_log_change(
    monkeypatch, tmp_path: Path, template_path: Path, *, filename: str, mutator
) -> None:
    path = tmp_path / filename
    _build_balance_only_incremental_fixture(path, template_path)
    monkeypatch.setattr(
        mjw, "assign_trade_numbers_and_create_folders", lambda *_args, **_kwargs: {}
    )
    before_bytes = path.read_bytes()
    original_preserve = mjw._preserve_candidate_ooxml

    def mutate_candidate(candidate, *args, **kwargs):
        result = original_preserve(candidate, *args, **kwargs)
        workbook = load_workbook(candidate, data_only=False, keep_links=False)
        try:
            trade_log = workbook["Trade Log"]
            row_number = _trade_log_row_by_id(trade_log, "t1")
            mutator(trade_log.cell(row_number, _header_col(trade_log, "Symbol")))
            workbook.save(candidate)
        finally:
            workbook.close()
        return result

    monkeypatch.setattr(mjw, "_preserve_candidate_ooxml", mutate_candidate)
    with pytest.raises(RuntimeError, match="Trade Log preservation verification failed"):
        update_master_journal_workbook_incremental(
            path,
            [],
            account_balance=_oanda_demo_balance_update(),
            expected_survivor_row_ids=["t1", "t2"],
        )
    assert path.read_bytes() == before_bytes


def test_balance_only_incremental_rejects_trade_log_value_change_atomically(
    monkeypatch, tmp_path: Path, balance_only_incremental_template: Path
):
    _assert_balance_only_incremental_rejects_candidate_trade_log_change(
        monkeypatch,
        tmp_path,
        balance_only_incremental_template,
        filename="balance-only-value.xlsx",
        mutator=lambda cell: setattr(cell, "value", "tampered symbol"),
    )


def test_balance_only_incremental_rejects_trade_log_style_change_atomically(
    monkeypatch, tmp_path: Path, balance_only_incremental_template: Path
):
    _assert_balance_only_incremental_rejects_candidate_trade_log_change(
        monkeypatch,
        tmp_path,
        balance_only_incremental_template,
        filename="balance-only-style.xlsx",
        mutator=lambda cell: setattr(
            cell, "fill", PatternFill("solid", fgColor="FF0000FF")
        ),
    )


def test_incremental_workbook_rejects_empty_rows_without_balance(
    tmp_path: Path,
):
    path = tmp_path / "incremental-empty-without-balance.xlsx"
    build_master_journal_workbook(sample_snapshot(), path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match="at least one changed row",
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [])

    assert exc_info.value.unsafe_full_rebuild is False
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match="account label and numeric balance",
    ) as invalid_balance:
        update_master_journal_workbook_incremental(
            path,
            [],
            account_balance={},
        )

    assert invalid_balance.value.unsafe_full_rebuild is False
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_workbook_rejects_formula_in_managed_target_without_touching_original(
    tmp_path: Path,
):
    path = tmp_path / "incremental-formula.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    ws.cell(_trade_log_row_by_id(ws, "t1"), _header_col(ws, "Commission")).value = "=1+1"
    wb.save(path)
    wb.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible, match="formula"
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [snapshot["items"][0]])

    assert exc_info.value.unsafe_full_rebuild is True
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_workbook_marks_authored_first_unused_row_as_unsafe(
    tmp_path: Path,
):
    path = tmp_path / "incremental-authored-unused-row.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    first_unused_row = max(
        _trade_log_row_by_id(ws, row_id) for row_id in ("t1", "t2")
    ) + 1
    ws.cell(first_unused_row, _header_col(ws, "Symbol")).comment = Comment(
        "authored spacer content", "Trader"
    )
    wb.save(path)
    wb.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    appended = dict(snapshot["items"][0])
    appended["id"] = "t3"

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible, match="authored content"
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [appended])

    assert exc_info.value.unsafe_full_rebuild is True
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_workbook_appends_into_identically_preformatted_blank_row(
    tmp_path: Path,
):
    path = tmp_path / "incremental-identical-preformatted-row.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    source_row = _trade_log_row_by_id(ws, "t2")
    target_row = source_row + 1
    for col in range(1, len(TRADE_LOG_HEADERS) + 1):
        source = ws.cell(source_row, col)
        target = ws.cell(target_row, col)
        target._style = copy(source._style)
        target.protection = copy(source.protection)
        target.number_format = source.number_format
    ws.row_dimensions[target_row].height = ws.row_dimensions[source_row].height
    wb.save(path)
    wb.close()
    appended = dict(snapshot["items"][0])
    appended["id"] = "t3"

    result = update_master_journal_workbook_incremental(
        path,
        [appended],
        expected_survivor_row_ids=["t1", "t2", "t3"],
    )

    assert result["ok"] is True
    assert result["inserted_row_ids"] == ["t3"]
    assert result["affected_row_numbers"] == [target_row]
    wb = load_workbook(path)
    try:
        assert _trade_log_row_by_id(wb["Trade Log"], "t3") == target_row
    finally:
        wb.close()


@pytest.mark.parametrize("authored_kind", ["cell_style", "row_height"])
def test_incremental_workbook_preserves_blank_authored_append_presentation(
    tmp_path: Path,
    authored_kind: str,
):
    path = tmp_path / f"incremental-authored-{authored_kind}.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    first_unused_row = max(
        _trade_log_row_by_id(ws, row_id) for row_id in ("t1", "t2")
    ) + 1
    if authored_kind == "cell_style":
        ws.cell(
            first_unused_row,
            _header_col(ws, "Commission"),
        ).border = Border(
            left=Side(style="double", color="FF123456"),
            bottom=Side(style="thick", color="FF654321"),
        )
    else:
        ws.row_dimensions[first_unused_row].height = 42.25
    wb.save(path)
    wb.close()
    appended = dict(snapshot["items"][0])
    appended["id"] = "t3"

    result = update_master_journal_workbook_incremental(
        path,
        [appended],
        expected_survivor_row_ids=["t1", "t2", "t3"],
    )

    assert result["ok"] is True
    assert result["inserted_row_ids"] == ["t3"]
    wb = load_workbook(path)
    try:
        ws = wb["Trade Log"]
        assert _trade_log_row_by_id(ws, "t3") == first_unused_row
        if authored_kind == "cell_style":
            styled = ws.cell(
                first_unused_row,
                _header_col(ws, "Commission"),
            )
            assert styled.border.left.style == "double"
            assert styled.border.bottom.style == "thick"
        else:
            assert ws.row_dimensions[first_unused_row].height == pytest.approx(
                42.25
            )
    finally:
        wb.close()


def test_incremental_workbook_marks_external_formula_reference_as_unsafe(
    tmp_path: Path,
):
    path = tmp_path / "incremental-external-formula.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    wb[STATS1_SHEET]["Z250"] = "='[linked.xlsx]Sheet1'!A1"
    wb.save(path)
    wb.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible, match="external workbook references"
    ) as exc_info:
        update_master_journal_workbook_incremental(path, [snapshot["items"][0]])

    assert exc_info.value.unsafe_full_rebuild is True
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_workbook_marks_stats2_managed_formula_as_unsafe(
    tmp_path: Path,
):
    path = tmp_path / "incremental-stats2-formula.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append(
        {
            "account_label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
        }
    )
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    stats2 = wb[STATS2_SHEET]
    headers = {
        str(stats2.cell(2, col).value or ""): col
        for col in range(1, stats2.max_column + 1)
    }
    account_row = next(
        row
        for row in range(3, stats2.max_row + 1)
        if stats2.cell(row, headers["Account"]).value == "OANDA DEMO"
    )
    stats2.cell(account_row, headers["Balance"]).value = "=1+1"
    wb.save(path)
    wb.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible, match="formula in a managed cell"
    ) as exc_info:
        update_master_journal_workbook_incremental(
            path,
            [],
            account_balance={
                "account_label": "OANDA DEMO",
                "balance": 2000.0,
                "currency": "AUD",
            },
        )

    assert exc_info.value.unsafe_full_rebuild is True
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_and_preservation_reject_unaffected_stats2_cached_formula(
    tmp_path: Path,
):
    path = tmp_path / "incremental-stats2-unaffected-cached-formula.xlsx"
    snapshot = sample_snapshot()
    snapshot["balances"].append(
        {
            "account_label": "OANDA DEMO",
            "balance": 1000.0,
            "currency": "AUD",
        }
    )
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path, data_only=False)
    stats2 = wb[STATS2_SHEET]
    headers = {
        str(stats2.cell(2, col).value or ""): col
        for col in range(1, stats2.max_column + 1)
    }
    formula_row = next(
        row
        for row in range(3, stats2.max_row + 1)
        if stats2.cell(row, headers["Account"]).value == "BYBIT"
    )
    formula_coordinate = stats2.cell(
        formula_row, headers["Balance"]
    ).coordinate
    stats2[formula_coordinate] = "=100+1"
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(
        path,
        STATS2_SHEET,
        formula_coordinate,
        101,
    )
    cached_wb = load_workbook(path, data_only=True)
    try:
        assert cached_wb[STATS2_SHEET][formula_coordinate].value == 101
    finally:
        cached_wb.close()
    parsed = read_master_journal_source(path)
    bybit_balance = next(
        balance
        for balance in parsed["balances"]
        if balance["account_label"] == "BYBIT"
    )
    assert bybit_balance["balance"] == pytest.approx(101)
    before = path.read_bytes()

    with pytest.raises(
        IncrementalWorkbookUpdateNotEligible,
        match=f"formula in a managed cell.*{formula_coordinate}",
    ) as incremental_error:
        update_master_journal_workbook_incremental(
            path,
            [],
            account_balance={
                "account_label": "OANDA DEMO",
                "balance": 2000.0,
                "currency": "AUD",
            },
        )

    assert incremental_error.value.unsafe_full_rebuild is True
    assert path.read_bytes() == before
    with pytest.raises(
        RuntimeError,
        match=f"Preservation-mode.*managed cell.*{formula_coordinate}",
    ):
        update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
        )
    assert path.read_bytes() == before


def test_incremental_workbook_rejects_duplicate_workbook_row_ids_without_touching_original(
    tmp_path: Path,
):
    path = tmp_path / "incremental-duplicate.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    wb = load_workbook(path)
    ws = wb["Trade Log"]
    ws.cell(_trade_log_row_by_id(ws, "t2"), _header_col(ws, "Row ID")).value = "t1"
    wb.save(path)
    wb.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(IncrementalWorkbookUpdateNotEligible, match="duplicate Row ID"):
        update_master_journal_workbook_incremental(path, [snapshot["items"][0]])

    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_incremental_workbook_candidate_validation_failure_is_atomic(
    tmp_path: Path,
    monkeypatch,
):
    from tools import master_journal_workbook as mjw

    path = tmp_path / "incremental-atomic.xlsx"
    snapshot = sample_snapshot()
    build_master_journal_workbook(snapshot, path)
    before_bytes = path.read_bytes()
    real_load_workbook = mjw.load_workbook

    def fail_candidate_load(candidate_path, *args, **kwargs):
        if ".incremental-" in Path(candidate_path).name:
            raise RuntimeError("simulated candidate validation failure")
        return real_load_workbook(candidate_path, *args, **kwargs)

    monkeypatch.setattr(mjw, "load_workbook", fail_candidate_load)
    changed = dict(snapshot["items"][0])
    changed["net_profit"] = 99.0
    with pytest.raises(RuntimeError, match="simulated candidate validation failure"):
        update_master_journal_workbook_incremental(path, [changed])

    assert path.read_bytes() == before_bytes
    assert list(tmp_path.glob(".*.incremental-*.tmp.xlsx")) == []


def _font_alignment_signature(cell):
    return (
        mjw._contract_xml(cell.font),
        mjw._contract_xml(cell.alignment),
    )


def _workbook_semantic_idempotence_fingerprint(path: Path) -> str:
    wb = load_workbook(path, data_only=False, keep_links=False)
    try:
        values = {
            ws.title: {
                f"{get_column_letter(col)}{row}": mjw._contract_cell_value(
                    cell.value
                )
                for (row, col), cell in sorted(ws._cells.items())
                if cell.value not in (None, "")
            }
            for ws in wb.worksheets
        }
        report_label_presentation = {
            ws.title: {
                str(row): {
                    "font": mjw._contract_xml(ws.cell(row, 1).font),
                    "alignment": mjw._contract_xml(
                        ws.cell(row, 1).alignment
                    ),
                    "fill": mjw._contract_xml(ws.cell(row, 1).fill),
                }
                for row, _spec in mjw._report_spec_rows(ws)
            }
            for ws in wb.worksheets
            if ws.title == REPORT_YEARLY_SHEET
            or (ws.title.isdigit() and int(ws.title) >= 2018)
        }
        payload = {
            "preservation": mjw._workbook_preservation_contract(wb),
            "managed_statistics": (
                mjw._managed_statistics_presentation_contract(wb)
            ),
            "values": values,
            "report_label_presentation": report_label_presentation,
        }
    finally:
        wb.close()
    chart_snapshot = mjw._snapshot_chart_ooxml(path)
    payload["charts"] = {
        "parts": {
            name: hashlib.sha256(content).hexdigest()
            for name, content in chart_snapshot["parts"].items()
        },
        "relationships": list(chart_snapshot["relationships"]),
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def test_report_inline_extrema_use_numeric_fallback_and_preserve_existing_source_text():
    wb = Workbook()
    ws = wb.active
    ws.title = "2018"
    bucket = {
        "min_r_multiple_losers": -1.25,
        "max_r_multiple": 2.5,
    }
    mjw._write_report_sheet(ws, ["January"], [bucket])
    rows = {
        spec[0]: row
        for row, spec in mjw._report_spec_rows(ws)
        if spec[0] in {"Max R loss", "Max R win"}
    }
    assert ws.cell(rows["Max R loss"], 2).value == pytest.approx(-1.25)
    assert ws.cell(rows["Max R win"], 2).value == pytest.approx(2.5)

    existing = "-1.250R - EURUSD 2018-01-03"
    ws.cell(rows["Max R loss"], 2).value = existing
    diagnostics = {}
    mjw._update_report_sheet_preserving_layout(
        ws,
        ["January"],
        [bucket],
        diagnostics,
    )
    assert ws.cell(rows["Max R loss"], 2).value == existing
    assert ws.cell(rows["Max R loss"], 2).coordinate in diagnostics[
        "preserved_report_values_without_safe_source"
    ]["2018"]
    wb.close()


def test_recommendation_relationship_targets_are_canonically_percent_encoded(
    tmp_path: Path,
):
    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(
        sample_snapshot(),
        path,
        publish_recommendation_assets=False,
    )
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    market_cols = mjw._stats1_market_columns(stats1)
    expected = set()
    links = {}
    for metric in ("stop", "target"):
        for market in ("overall", "fx", "crypto"):
            target = mjw._recommendation_asset_relative_path(
                path,
                f"{market}-{metric}.html",
            )
            expected.add(target)
            links[(market, metric)] = target
    for row in range(2, stats1.max_row + 1):
        if str(stats1.cell(row, 1).value or "").strip().casefold() != "recommendation":
            continue
        previous = str(stats1.cell(row - 1, 1).value or "").casefold()
        metric = "stop" if "stop" in previous else "target"
        for market, col in market_cols.items():
            stats1.cell(row, col).value = "Open chart"
            stats1.cell(row, col).hyperlink = (
                f"Trading Journal.assets/recommendations/{market}-{metric}.html"
            )
    mjw._apply_recommendation_chart_hyperlinks(
        wb,
        {"links": links},
    )
    wb.save(path)
    wb.close()

    assert expected == {
        f"Trading%20Journal.assets/recommendations/{market}-{metric}.html"
        for metric in ("stop", "target")
        for market in ("overall", "fx", "crypto")
    }
    wb = load_workbook(path, data_only=False)
    try:
        actual = {
            cell.hyperlink.target
            for row in wb[STATS1_SHEET].iter_rows()
            for cell in row
            if cell.hyperlink
            and "recommendations" in str(cell.hyperlink.target)
        }
    finally:
        wb.close()
    assert actual == expected
    relationship_targets = set(
        _worksheet_relationship_targets(path, STATS1_SHEET)
    )
    assert expected.issubset(relationship_targets)
    assert not any("Trading Journal.assets" in target for target in relationship_targets)


def test_preservation_resync_uses_outcome_subsets_preserves_unchanged_win_rates_and_has_stable_styles(
    tmp_path: Path,
):
    snapshot = sample_snapshot()
    fx_loss = dict(snapshot["items"][0])
    fx_loss.update(
        id="t3",
        symbol="EURUSD",
        open_time="2026-05-03T00:00:00Z",
        close_time="2026-05-03T01:00:00Z",
        net_profit=-30.0,
        result_pct=-0.7,
        r_multiple=-0.5,
        stop_loss=1.08,
        take_profit=1.14,
    )
    crypto_win = dict(snapshot["items"][1])
    crypto_win.update(
        id="t4",
        symbol="BTCUSDT",
        open_time="2026-05-04T00:00:00Z",
        close_time="2026-05-04T01:00:00Z",
        net_profit=80.0,
        result_pct=1.4,
        r_multiple=1.1,
        stop_loss=58000,
        take_profit=63000,
    )
    snapshot["items"].extend([fx_loss, crypto_win])
    wrong_keys = (
        "avg_stop_pct_winners",
        "avg_target_pct_winners",
        "avg_stop_pct_losers",
        "avg_target_pct_losers",
    )
    wrong_bucket = {key: 99.0 for key in wrong_keys}
    risk = snapshot["stats"]["groups"]["risk_expectancy"]
    risk.update(wrong_bucket)
    risk["by_market"] = {
        "overall": dict(wrong_bucket),
        "fx": dict(wrong_bucket),
        "crypto": dict(wrong_bucket),
    }

    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]
    for section, labels in (
        ("Winners", ("Avg stop %", "Avg target %")),
        ("Losers", ("Avg stop %", "Avg target %")),
    ):
        start, end = mjw._stats1_section_bounds(stats1, section)
        for label in labels:
            row = next(
                row
                for row in range(start + 1, end + 1)
                if str(stats1.cell(row, 1).value or "").strip() == label
            )
            for col in (2, 3, 4):
                stats1.cell(row, col).value = 0.99
    for row in range(13, 17):
        stats1.cell(row, 8).fill = PatternFill("solid", fgColor=PROFIT_FILL)
        stats1.cell(row, 9).fill = PatternFill("solid", fgColor=LOSS_FILL)

    symbols = wb[SYMBOLS_SHEET]
    symbol_headers = _instrument_averages_header_map(symbols)
    eurusd_row = next(
        row
        for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
        if str(symbols.cell(row, symbol_headers["Symbol"]).value or "").upper()
        == "EURUSD"
    )
    sentinel_win_rate = 0.777
    symbols.cell(eurusd_row, symbol_headers["Win Rate %"]).value = (
        sentinel_win_rate
    )
    wb.save(path)
    wb.close()

    expected_metrics = mjw._dashboard_extended_metrics(
        snapshot["items"],
        {},
    )

    def resync(active_snapshot):
        result = update_master_journal_workbook_data_only(
            path,
            active_snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True
        Path(result["candidate_path"]).replace(path)
        return result

    first = resync(snapshot)
    first_style_signature = _style_table_signature(path)
    first_value_fingerprint = _workbook_semantic_idempotence_fingerprint(path)
    second = resync(snapshot)
    assert _style_table_signature(path) == first_style_signature
    assert _workbook_semantic_idempotence_fingerprint(path) == (
        first_value_fingerprint
    )
    assert first["diagnostics"]["symbol_win_rate_inputs_unchanged"] is True
    assert second["diagnostics"]["symbol_win_rate_inputs_unchanged"] is True

    wb = load_workbook(path, data_only=False)
    try:
        stats1 = wb[STATS1_SHEET]
        assert stats1.max_column == 4
        assert not any(col > 4 for _row, col in stats1._cells)
        market_cols = mjw._stats1_market_columns(stats1)
        for section, suffix in (("Winners", "winners"), ("Losers", "losers")):
            start, end = mjw._stats1_section_bounds(stats1, section)
            for label, key in (
                ("Avg stop %", f"avg_stop_pct_{suffix}"),
                ("Avg target %", f"avg_target_pct_{suffix}"),
            ):
                row = next(
                    row
                    for row in range(start + 1, end + 1)
                    if str(stats1.cell(row, 1).value or "").strip() == label
                )
                for market, col in market_cols.items():
                    assert stats1.cell(row, col).value == pytest.approx(
                        expected_metrics[market][key] / 100.0
                    )
        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        eurusd_row = next(
            row
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
            if str(symbols.cell(row, headers["Symbol"]).value or "").upper()
            == "EURUSD"
        )
        assert symbols.cell(eurusd_row, headers["Win Rate %"]).value == pytest.approx(
            sentinel_win_rate
        )
    finally:
        wb.close()

    changed_snapshot = deepcopy(snapshot)
    changed_snapshot["items"][0]["net_profit"] = -120.5
    changed_snapshot["items"][0]["result_pct"] = -2.3
    changed_snapshot["items"][0]["r_multiple"] = -1.2
    changed_snapshot["stats"]["by_instrument"][0]["wins"] = 0
    changed_snapshot["stats"]["by_instrument"][0]["losses"] = 2
    changed_snapshot["stats"]["by_instrument"][0]["win_rate_pct"] = 0
    changed = resync(changed_snapshot)
    assert changed["diagnostics"]["symbol_win_rate_inputs_unchanged"] is False
    wb = load_workbook(path, data_only=False)
    try:
        symbols = wb[SYMBOLS_SHEET]
        headers = _instrument_averages_header_map(symbols)
        eurusd_row = next(
            row
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
            if str(symbols.cell(row, headers["Symbol"]).value or "").upper()
            == "EURUSD"
        )
        assert symbols.cell(eurusd_row, headers["Win Rate %"]).value == 0
    finally:
        wb.close()


def test_preservation_resync_preserves_exact_trade_log_profit_percent_fractions(
    tmp_path: Path,
):
    exact_fraction = -0.003551221861081017
    stale_changed_fraction = 0.0043210987654321
    changed_result_pct = -1.2345
    snapshot = sample_snapshot()
    snapshot["items"][0]["result_pct"] = exact_fraction * 100.0
    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )

    wb = load_workbook(path, data_only=False)
    try:
        trade_log = wb[mjw.TRADE_LOG_SHEET]
        headers = _trade_log_header_map(trade_log)
        row_id_col = headers["Row ID"]
        profit_col = headers["Profit %"]
        rows_by_id = {
            str(trade_log.cell(row, row_id_col).value): row
            for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
        }
        unchanged_row = rows_by_id["t1"]
        changed_row = rows_by_id["t2"]
        unchanged_profit = trade_log.cell(unchanged_row, profit_col)
        changed_profit = trade_log.cell(changed_row, profit_col)
        unchanged_profit.value = exact_fraction
        changed_profit.value = stale_changed_fraction
        unchanged_profit_format = unchanged_profit.number_format
        unrelated_values = {
            "unchanged_symbol": trade_log.cell(unchanged_row, headers["Symbol"]).value,
            "unchanged_net_pnl": trade_log.cell(unchanged_row, headers["Net P/L"]).value,
            "changed_net_pnl": trade_log.cell(changed_row, headers["Net P/L"]).value,
        }
        wb.save(path)
    finally:
        wb.close()

    changed_snapshot = deepcopy(snapshot)
    changed_snapshot["items"][1]["result_pct"] = changed_result_pct

    def resync():
        result = update_master_journal_workbook_data_only(
            path,
            changed_snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True
        Path(result["candidate_path"]).replace(path)
        return result

    first = resync()
    assert first["diagnostics"]["exact_trade_log_profit_percent_fractions_restored"] >= 1
    wb = load_workbook(path, data_only=False)
    try:
        trade_log = wb[mjw.TRADE_LOG_SHEET]
        headers = _trade_log_header_map(trade_log)
        row_id_col = headers["Row ID"]
        profit_col = headers["Profit %"]
        rows_by_id = {
            str(trade_log.cell(row, row_id_col).value): row
            for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
        }
        unchanged_row = rows_by_id["t1"]
        changed_row = rows_by_id["t2"]
        assert trade_log.cell(unchanged_row, profit_col).value == exact_fraction
        assert trade_log.cell(changed_row, profit_col).value == changed_result_pct / 100.0
        assert trade_log.cell(changed_row, profit_col).value != stale_changed_fraction
        assert trade_log.cell(unchanged_row, profit_col).number_format == unchanged_profit_format
        assert trade_log.cell(unchanged_row, headers["Symbol"]).value == unrelated_values["unchanged_symbol"]
        assert trade_log.cell(unchanged_row, headers["Net P/L"]).value == unrelated_values["unchanged_net_pnl"]
        assert trade_log.cell(changed_row, headers["Net P/L"]).value == unrelated_values["changed_net_pnl"]
        changed_profit_format = trade_log.cell(changed_row, profit_col).number_format
    finally:
        wb.close()

    second = resync()
    assert second["diagnostics"]["exact_trade_log_profit_percent_fractions_restored"] >= 1
    wb = load_workbook(path, data_only=False)
    try:
        trade_log = wb[mjw.TRADE_LOG_SHEET]
        headers = _trade_log_header_map(trade_log)
        row_id_col = headers["Row ID"]
        profit_col = headers["Profit %"]
        rows_by_id = {
            str(trade_log.cell(row, row_id_col).value): row
            for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
        }
        assert trade_log.cell(rows_by_id["t1"], profit_col).value == exact_fraction
        assert trade_log.cell(rows_by_id["t2"], profit_col).value == changed_result_pct / 100.0
        assert trade_log.cell(rows_by_id["t1"], profit_col).number_format == unchanged_profit_format
        assert trade_log.cell(rows_by_id["t2"], profit_col).number_format == changed_profit_format
    finally:
        wb.close()


def test_checked_in_follow_up_workbook_matches_parent_regression_values(
    tmp_path: Path,
):
    parent_path = _git_workbook_fixture(
        "db58d4357b5ad59896977ea6a0ce0175aae744fe",
        tmp_path,
    )
    current_path = Path("journal/Trading Journal.xlsx")
    parent = load_workbook(parent_path, data_only=False)
    current = load_workbook(current_path, data_only=False)
    try:
        expected_stats1 = {
            "B43": 0.00825001214023611,
            "C43": 0.001408374914534827,
            "D43": 0.03301022305229791,
            "B46": 0.02050432835416064,
            "C46": 0.00331716938910343,
            "D46": 0.07937528664826464,
            "B60": 0.01095291800287766,
            "C60": 0.001450852693278441,
            "D60": 0.03447221440748848,
            "B63": 0.032589728043436,
            "C63": 0.003853497734971225,
            "D63": 0.1005498639554257,
        }
        stats1 = current[STATS1_SHEET]
        assert {
            coordinate: stats1[coordinate].value
            for coordinate in expected_stats1
        } == expected_stats1
        assert stats1.max_column == 4
        assert not any(col > 4 for _row, col in stats1._cells)

        def symbol_win_rates(wb):
            ws = wb[SYMBOLS_SHEET]
            headers = _instrument_averages_header_map(ws)
            return {
                str(ws.cell(row, headers["Symbol"]).value or "").strip().upper():
                ws.cell(row, headers["Win Rate %"]).value
                for row in range(
                    INSTRUMENT_AVERAGES_DATA_START_ROW,
                    ws.max_row + 1,
                )
                if ws.cell(row, headers["Symbol"]).value not in (None, "")
            }

        assert symbol_win_rates(current) == symbol_win_rates(parent)
        assert {
            symbol: symbol_win_rates(current)[symbol]
            for symbol in (
                "USDCAD",
                "GBPUSD",
                "EURUSD",
                "USDJPY",
                "USDCHF",
                "NZDUSD",
                "CHFJPY",
            )
        } == {
            "USDCAD": 0.3680555555555556,
            "GBPUSD": 0.319672131147541,
            "EURUSD": 0.3916666666666667,
            "USDJPY": 0.2978723404255319,
            "USDCHF": 0.3970588235294117,
            "NZDUSD": 0.2142857142857143,
            "CHFJPY": 0.3076923076923077,
        }

        populated_extrema = 0
        for sheet_name in (
            REPORT_YEARLY_SHEET,
            *[str(year) for year in range(2018, 2027)],
        ):
            parent_sheet = parent[sheet_name]
            current_sheet = current[sheet_name]
            for label in ("Max R loss", "Max R win"):
                parent_row = next(
                    row
                    for row in range(1, parent_sheet.max_row + 1)
                    if str(parent_sheet.cell(row, 1).value or "").strip()
                    == label
                )
                current_row = next(
                    row
                    for row in range(1, current_sheet.max_row + 1)
                    if str(current_sheet.cell(row, 1).value or "").strip()
                    == label
                )
                parent_values = [
                    parent_sheet.cell(parent_row, col).value
                    for col in range(2, parent_sheet.max_column + 1)
                ]
                current_values = [
                    current_sheet.cell(current_row, col).value
                    for col in range(2, current_sheet.max_column + 1)
                ]
                assert current_values == parent_values
                populated_extrema += sum(
                    value not in (None, "") for value in current_values
                )
                if sheet_name == "2026":
                    assert all(value in (None, "") for value in current_values)
        assert populated_extrema == 176

        expected_links = {
            "B25": "Trading%20Journal.assets/recommendations/overall-stop.html",
            "C25": "Trading%20Journal.assets/recommendations/fx-stop.html",
            "D25": "Trading%20Journal.assets/recommendations/crypto-stop.html",
            "B29": "Trading%20Journal.assets/recommendations/overall-target.html",
            "C29": "Trading%20Journal.assets/recommendations/fx-target.html",
            "D29": "Trading%20Journal.assets/recommendations/crypto-target.html",
        }
        assert {
            coordinate: stats1[coordinate].hyperlink.target
            for coordinate in expected_links
        } == expected_links
    finally:
        current.close()
        parent.close()

    assert set(expected_links.values()).issubset(
        set(_worksheet_relationship_targets(current_path, STATS1_SHEET))
    )


def test_recommendation_svg_and_html_bounds_scale_inside_wide_and_narrow_views():
    observations = [
        {
            "label": "EURUSD 2026-01-01 t1",
            "symbol": "EURUSD",
            "date": "2026-01-01",
            "id": "t1",
            "outcome": "winner",
            "value": 0.00123456,
            "context": "original stop distance",
        },
        {
            "label": "BTCUSDT 2026-01-02 t2",
            "symbol": "BTCUSDT",
            "date": "2026-01-02",
            "id": "t2",
            "outcome": "loser",
            "value": 12.98765432,
            "context": "original stop distance",
        },
        {
            "label": "XAUUSD 2026-01-03 t3",
            "symbol": "XAUUSD",
            "date": "2026-01-03",
            "id": "t3",
            "outcome": "winner",
            "value": 6.25,
            "context": "original stop distance",
        },
    ]
    payload = {
        STOP_RECOMMENDATION_HEADER: "Decrease stop — Recommended: 5.25%",
        "stop_loss_recommended_pct": 5.25,
        "eligible_stop_loss_wins": 2,
        "eligible_stop_loss_losses": 1,
        "stop_loss_excluded_reasons": {},
    }
    html = mjw._recommendation_chart_html(
        scope_label="Overall",
        metric="stop",
        payload=payload,
        observations=observations,
        excluded=[],
    )
    svg_match = re.search(r"(<svg\b.*?</svg>)", html, re.DOTALL)
    assert svg_match is not None
    root = ET.fromstring(svg_match.group(1))
    min_x, min_y, width, height = map(float, root.attrib["viewBox"].split())
    max_x, max_y = min_x + width, min_y + height
    plot_left = float(root.attrib["data-plot-left"])
    plot_right = float(root.attrib["data-plot-right"])
    plot_top = float(root.attrib["data-plot-top"])
    plot_bottom = float(root.attrib["data-plot-bottom"])
    assert (plot_left, plot_right, plot_top, plot_bottom) == (
        118.0,
        996.0,
        48.0,
        416.0,
    )

    computed_bounds = []
    for element in root.iter():
        role = element.attrib.get("data-role")
        if role == "plot-border":
            x = float(element.attrib["x"])
            y = float(element.attrib["y"])
            computed_bounds.append(
                (
                    x,
                    y,
                    x + float(element.attrib["width"]),
                    y + float(element.attrib["height"]),
                    role,
                )
            )
        elif role == "observation":
            x = float(element.attrib["cx"])
            y = float(element.attrib["cy"])
            radius = float(element.attrib["r"])
            stroke_extent = float(element.attrib["stroke-width"]) / 2.0
            extent = radius + stroke_extent
            computed_bounds.append(
                (x - extent, y - extent, x + extent, y + extent, role)
            )
        elif role in {
            "tick-label",
            "recommendation-label",
            "x-axis-title",
            "y-axis-title",
        }:
            text_value = "".join(element.itertext())
            font_size = 11.0 if role == "tick-label" else 13.0
            text_width = max(font_size * 0.62 * len(text_value), font_size)
            x = float(element.attrib["x"])
            y = float(element.attrib["y"])
            if role == "y-axis-title":
                computed_bounds.append(
                    (
                        x - font_size * 0.65,
                        y - text_width / 2,
                        x + font_size * 0.65,
                        y + text_width / 2,
                        role,
                    )
                )
            else:
                anchor = element.attrib.get("text-anchor", "start")
                left = (
                    x - text_width
                    if anchor == "end"
                    else x - text_width / 2
                    if anchor == "middle"
                    else x
                )
                computed_bounds.append(
                    (
                        left,
                        y - font_size,
                        left + text_width,
                        y + font_size * 0.3,
                        role,
                    )
                )

    assert {bound[4] for bound in computed_bounds} >= {
        "plot-border",
        "observation",
        "tick-label",
        "recommendation-label",
        "x-axis-title",
        "y-axis-title",
    }
    for left, top, right, bottom, role in computed_bounds:
        assert min_x <= left <= right <= max_x, (role, left, right)
        assert min_y <= top <= bottom <= max_y, (role, top, bottom)

    assert '<div class="recommendation-chart-scroll"><svg' in html
    assert ".recommendation-chart-scroll{overflow-x:auto}" in html
    assert re.search(
        r"\.chart\{[^}]*width:auto;[^}]*max-width:none;"
        r"[^}]*height:520px;[^}]*min-width:1040px;[^}]*overflow:visible",
        html,
    )
    assert "overflow-y:" not in html
    assert "@media(max-width:600px)" in html
    assert float(root.attrib["width"]) == width == 1040.0
    assert float(root.attrib["height"]) == height == 520.0

    assert "Eligible trade observations (deterministic input order)" in html
    assert not re.search(r"<(?:script|iframe)\b|\bhttps?://", html)


def test_recommendation_svg_high_density_preserves_every_marker_without_x_compression():
    observation_count = 1026
    observations = [
        {
            "label": f"EURUSD 2026-01-01 dense-{index:04d}",
            "symbol": "EURUSD",
            "date": "2026-01-01",
            "id": f"dense-{index:04d}",
            "outcome": "winner" if index % 2 == 0 else "loser",
            "value": (index % 101) / 10.0,
            "context": "representative dense original stop distance",
        }
        for index in range(observation_count)
    ]
    payload = {
        STOP_RECOMMENDATION_HEADER: "Decrease stop — Recommended: 5.25%",
        "stop_loss_recommended_pct": 5.25,
        "eligible_stop_loss_wins": observation_count // 2,
        "eligible_stop_loss_losses": observation_count // 2,
        "stop_loss_excluded_reasons": {},
    }

    html = mjw._recommendation_chart_html(
        scope_label="Overall",
        metric="stop",
        payload=payload,
        observations=observations,
        excluded=[],
    )
    svg_match = re.search(r"(<svg\b.*?</svg>)", html, re.DOTALL)
    assert svg_match is not None
    root = ET.fromstring(svg_match.group(1))
    circles = [
        element
        for element in root.iter()
        if element.attrib.get("data-role") == "observation"
    ]

    assert int(root.attrib["data-observation-count"]) == observation_count
    assert len(circles) == observation_count
    assert [int(circle.attrib["data-observation-index"]) for circle in circles] == list(
        range(observation_count)
    )
    assert [next(iter(circle)).text for circle in circles[:3]] == [
        "EURUSD 2026-01-01 dense-0000: 0.00% — winner",
        "EURUSD 2026-01-01 dense-0001: 0.10% — loser",
        "EURUSD 2026-01-01 dense-0002: 0.20% — winner",
    ]

    width = float(root.attrib["width"])
    height = float(root.attrib["height"])
    plot_left = float(root.attrib["data-plot-left"])
    plot_right = float(root.attrib["data-plot-right"])
    plot_top = float(root.attrib["data-plot-top"])
    plot_bottom = float(root.attrib["data-plot-bottom"])
    radius = float(root.attrib["data-marker-radius"])
    stroke_width = float(root.attrib["data-marker-stroke-width"])
    minimum_center_spacing = float(root.attrib["data-marker-center-spacing"])
    extent = radius + stroke_width / 2.0
    centers = [float(circle.attrib["cx"]) for circle in circles]

    assert width > 1040.0
    assert height == 520.0
    assert min(b - a for a, b in zip(centers, centers[1:])) + 0.011 >= (
        minimum_center_spacing
    )
    assert centers[0] - extent >= plot_left
    assert centers[-1] + extent <= plot_right
    for circle in circles:
        cy = float(circle.attrib["cy"])
        assert plot_top <= cy - extent
        assert cy + extent <= plot_bottom

    assert '<div class="recommendation-chart-scroll"><svg' in html
    assert ".recommendation-chart-scroll{overflow-x:auto}" in html
    assert "overflow-y:" not in html
    assert "max-height:520px" in html  # observation tables only
    assert not re.search(r"\.recommendation-chart-scroll\{[^}]*height:", html)


def test_preservation_resync_reapplies_symbols_calendar_and_report_owned_presentation(
    tmp_path: Path,
):
    snapshot = sample_snapshot()
    snapshot["items"][0].update(
        symbol="USDCAD",
        open_time="2024-05-01T00:00:00Z",
        close_time="2024-05-01T01:00:00Z",
    )
    snapshot["items"][1].update(
        symbol="BTCUSDT",
        open_time="2025-06-01T00:00:00Z",
        close_time="2025-06-01T02:00:00Z",
        aths_atls="All-time low",
        near_win=True,
        early_close=True,
    )
    test_january = deepcopy(snapshot["items"][0])
    test_january.update(
        id="test-2026-jan",
        open_time="2026-01-02T00:00:00Z",
        close_time="2026-01-02T01:00:00Z",
        is_test_trade=True,
    )
    test_august = deepcopy(snapshot["items"][1])
    test_august.update(
        id="test-2026-aug",
        open_time="2026-08-02T00:00:00Z",
        close_time="2026-08-02T01:00:00Z",
        is_test_trade=True,
    )
    snapshot["items"].extend([test_january, test_august])
    summaries = {
        str(item["symbol"]).upper(): item
        for item in mjw._instrument_summary_rows_from_trade_rows(snapshot["items"])
    }
    snapshot["stats"]["by_instrument"] = [
        summaries["USDCAD"],
        summaries["BTCUSDT"],
    ]

    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    wb = load_workbook(path)
    symbols = wb[SYMBOLS_SHEET]
    headers = _instrument_averages_header_map(symbols)
    assert {headers[name] for name in ("All-time highs", "All-time lows", "Near win", "Early close")} == {
        19,
        20,
        27,
        28,
    }
    assert symbols["A3"].value == "USDCAD"
    assert [symbols[coordinate].value for coordinate in ("S3", "T3", "AA3", "AB3")] == [
        0,
        0,
        0,
        0,
    ]
    for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1):
        if symbols.cell(row, headers["Symbol"]).value in (None, ""):
            continue
        for header in mjw.SYMBOLS_ZERO_HIDE_COUNT_HEADERS:
            symbols.cell(row, headers[header]).number_format = "General"

    calendar_ws = wb["P&L Calendar"]
    for col, year in enumerate(range(2018, 2027), start=2):
        template_col = 2 if col % 2 == 0 else 3
        for row in range(1, 14):
            target = calendar_ws.cell(row, col)
            template = calendar_ws.cell(row, template_col)
            target._style = copy(template._style)
            if row > 1:
                target.value = None
        calendar_ws.cell(1, col).value = year
    assert calendar_ws["J1"].value == 2026
    calendar_ws["J2"].fill = PatternFill("solid", fgColor=PROFIT_FILL)
    calendar_ws["J9"].fill = PatternFill("solid", fgColor=PROFIT_FILL)

    report_names = [REPORT_YEARLY_SHEET, *[str(year) for year in range(2018, 2027)]]
    non_horizontal_alignment = {}
    for sheet_name in report_names:
        report = wb[sheet_name]
        last_managed_row = max(row for row, _spec in mjw._report_spec_rows(report))
        for row in range(1, last_managed_row + 1):
            for col in range(1, report.max_column + 1):
                if mjw._is_merged_non_anchor(report, row, col):
                    continue
                alignment = copy(report.cell(row, col).alignment)
                alignment.horizontal = "right" if (row + col) % 2 else None
                report.cell(row, col).alignment = alignment
        sentinel = report["B2"]
        sentinel.alignment = Alignment(
            horizontal="right",
            vertical="center",
            text_rotation=11,
            wrap_text=True,
            shrink_to_fit=True,
            indent=1,
            readingOrder=1,
        )
        alignment_without_horizontal = copy(sentinel.alignment)
        alignment_without_horizontal.horizontal = None
        non_horizontal_alignment[sheet_name] = mjw._contract_xml(
            alignment_without_horizontal
        )
    wb.save(path)
    wb.close()

    def assert_requested_presentation() -> None:
        checked = load_workbook(path, data_only=False)
        try:
            symbols = checked[SYMBOLS_SHEET]
            headers = _instrument_averages_header_map(symbols)
            assert symbols["A3"].value == "USDCAD"
            for coordinate in ("S3", "T3", "AA3", "AB3"):
                assert symbols[coordinate].value == 0
                assert isinstance(symbols[coordinate].value, (int, float))
                assert symbols[coordinate].number_format == mjw.ZERO_HIDE_FORMAT
            btc_row = next(
                row
                for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1)
                if symbols.cell(row, headers["Symbol"]).value == "BTCUSDT"
            )
            assert symbols.cell(btc_row, headers["All-time lows"]).value == 1
            assert symbols.cell(btc_row, headers["Near win"]).value == 1
            assert symbols.cell(btc_row, headers["Early close"]).value == 1
            for row in range(INSTRUMENT_AVERAGES_DATA_START_ROW, symbols.max_row + 1):
                if symbols.cell(row, headers["Symbol"]).value in (None, ""):
                    continue
                for header in mjw.SYMBOLS_ZERO_HIDE_COUNT_HEADERS:
                    cell = symbols.cell(row, headers[header])
                    assert cell.number_format == mjw.ZERO_HIDE_FORMAT
                    if cell.value is not None:
                        assert isinstance(cell.value, (int, float))

            calendar_ws = checked["P&L Calendar"]
            for month in [calendar.month_name[index] for index in range(1, 13)]:
                cell = _calendar_month_cell(calendar_ws, 2026, month)
                assert cell.value in (None, "")
                assert _cell_fill_rgb(cell) == ""
            assert _cell_fill_rgb(_calendar_month_cell(calendar_ws, 2024, "May")) == PROFIT_FILL
            assert _cell_fill_rgb(_calendar_month_cell(calendar_ws, 2025, "June")) == LOSS_FILL

            for sheet_name in report_names:
                report = checked[sheet_name]
                last_managed_row = max(
                    row for row, _spec in mjw._report_spec_rows(report)
                )
                for row in range(1, last_managed_row + 1):
                    for col in range(1, report.max_column + 1):
                        if mjw._is_merged_non_anchor(report, row, col):
                            continue
                        assert report.cell(row, col).alignment.horizontal == "left"
                sentinel_alignment = copy(report["B2"].alignment)
                sentinel_alignment.horizontal = None
                assert mjw._contract_xml(sentinel_alignment) == (
                    non_horizontal_alignment[sheet_name]
                )
        finally:
            checked.close()

    first = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert first["ok"] is True
    Path(first["candidate_path"]).replace(path)
    assert_requested_presentation()
    first_style_signature = _style_table_signature(path)
    first_semantic_fingerprint = _workbook_semantic_idempotence_fingerprint(path)

    second = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert second["ok"] is True
    Path(second["candidate_path"]).replace(path)
    assert_requested_presentation()
    assert _style_table_signature(path) == first_style_signature
    assert _workbook_semantic_idempotence_fingerprint(path) == first_semantic_fingerprint


def test_preservation_resync_repairs_semantic_statistics_and_is_idempotent(
    tmp_path: Path,
):
    snapshot = sample_snapshot()
    snapshot["items"][0].update(
        commission=0.01,
        commission_currency="AUD",
        timeframe="1H",
        pattern="Channel",
        analysis_balance_after_trade=1120.5,
    )
    snapshot["items"][1].update(
        open_time="2026-06-02T00:00:00Z",
        close_time="2026-06-02T02:00:00Z",
        commission=0.00187644,
        commission_currency="USDT",
        timeframe="4H",
        pattern="Range",
    )
    third = dict(snapshot["items"][0])
    third.update(
        id="t3",
        side="SELL",
        open_time="2026-05-03T00:00:00Z",
        close_time="2026-05-03T01:30:00Z",
        net_profit=-120.5,
        result_pct=-1.5,
        r_multiple=-0.9,
        stop_loss=1.11,
        take_profit=1.08,
        trade_duration_seconds=5400,
        analysis_balance_after_trade=1000.0,
        commission=0.02,
        commission_currency="AUD",
        timeframe="5MIN",
        pattern="Range",
    )
    snapshot["items"].append(third)

    path = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    wb = load_workbook(path)
    stats1 = wb[STATS1_SHEET]

    # Deliberately mixed, user-authored row-label typography must survive.
    label_styles = {
        43: Font(
            name="Aptos",
            size=10,
            bold=False,
            italic=True,
            color="FF123456",
        ),
        49: Font(
            name="Calibri",
            size=12,
            bold=True,
            italic=False,
            color="FF654321",
        ),
        84: Font(
            name="Arial",
            size=9,
            bold=False,
            italic=True,
            color="FF234567",
        ),
    }
    for index, (row, font) in enumerate(label_styles.items(), start=1):
        stats1.cell(row, 1).font = font
        stats1.cell(row, 1).alignment = Alignment(
            horizontal=("right" if index % 2 else "left"),
            vertical="center",
            indent=index,
        )
    stats1["A49"].fill = PatternFill("solid", fgColor="FFD9E1F2")

    # Give A26:D29 a distinctive thick outer group and thin interior edges.
    thick = Side(style="thick", color="FF315A7D")
    thin = Side(style="thin", color="FF789ABC")
    for row in range(26, 30):
        for col in range(1, 5):
            stats1.cell(row, col).border = Border(
                left=thick if col == 1 else thin,
                right=thick if col == 4 else thin,
                top=thick if row == 26 else thin,
                bottom=thick if row == 29 else thin,
            )

    green = PatternFill("solid", fgColor=PROFIT_FILL)
    red = PatternFill("solid", fgColor=LOSS_FILL)
    grey = PatternFill("solid", fgColor="FFE5E7EB")
    white = PatternFill("solid", fgColor="FFFFFFFF")
    corrupt_rows = set(range(63, 69)) | {43, 46, 49, 55, 76, 78, 79}
    corrupt_rows |= set(range(84, 90)) | set(range(93, 134))
    for row in sorted(corrupt_rows):
        for col in range(2, 5):
            cell = stats1.cell(row, col)
            cell.number_format = "0.00%"
            cell.fill = (
                green
                if 63 <= row <= 68
                else red
                if 84 <= row <= 89
                else white
            )
            font = copy(cell.font)
            font.bold = True
            font.italic = True
            cell.font = font
    for coordinate in ("A63", "A84", "A93", "A121", "A126"):
        stats1[coordinate].fill = grey

    manual_rule = FormulaRule(
        formula=["E20=5"],
        fill=PatternFill("solid", fgColor="FFF2CC"),
    )
    stats1.conditional_formatting.add("E20", manual_rule)
    validation = DataValidation(type="list", formula1='"Keep,Manual"')
    stats1.add_data_validation(validation)
    validation.add("E20")

    # Exercise preservation of unrelated values, formulas, merges, comments,
    # hyperlinks, dimensions, active/selected sheets, and report layout.
    sim_name = "MANUAL"
    sim = wb.create_sheet(sim_name)
    sim["N200"] = "manual sentinel"
    sim["N200"].comment = Comment("keep this comment", "Codex test")
    sim["N200"].hyperlink = "https://example.invalid/manual-sentinel"
    sim.merge_cells("N200:O200")
    sim.column_dimensions["N"].width = 27.25
    sim.row_dimensions[200].height = 31.5
    wb.active = wb.sheetnames.index("2021")
    for sheet in wb.worksheets:
        sheet.sheet_view.tabSelected = sheet.title == "2021"

    yearly = wb[REPORT_YEARLY_SHEET]
    yearly.freeze_panes = "B5"
    yearly.column_dimensions["A"].width = 37.25
    yearly.row_dimensions[2].height = 23.125
    report_names = [REPORT_YEARLY_SHEET, *[str(year) for year in range(2018, 2027)]]
    for sheet_name in report_names:
        report = wb[sheet_name]
        for row, _spec in mjw._report_spec_rows(report):
            report.cell(row, 1).fill = grey
            for col in range(2, report.max_column + 1):
                cell = report.cell(row, col)
                cell.number_format = "0.00%"
                cell.fill = green
                font = copy(cell.font)
                font.bold = True
                font.italic = True
                cell.font = font
        trailing_row = report.max_row + 1
        for col in range(1, report.max_column + 1):
            report.cell(trailing_row, col).fill = red if col % 2 else green
            report.cell(trailing_row, col).number_format = "0.00%"
            report.cell(trailing_row, col).border = Border(
                left=thin,
                right=thin,
                top=thin,
                bottom=thin,
            )
    wb.save(path)
    wb.close()

    source_wb = load_workbook(path)
    try:
        source_stats1 = source_wb[STATS1_SHEET]
        label_signature_before = {
            row: _font_alignment_signature(source_stats1.cell(row, 1))
            for row in range(1, source_stats1.max_row + 1)
            if source_stats1.cell(row, 1).value not in (None, "")
        }
        stats1_borders_before = {
            (row, col): _border_signature(source_stats1.cell(row, col))
            for row in range(1, source_stats1.max_row + 1)
            for col in range(1, 5)
        }
    finally:
        source_wb.close()

    first = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert first["ok"] is True
    assert first["diagnostics"]["preservation_contract_verified"] is True
    assert first["diagnostics"]["preservation_contract_source_sha256"] == (
        first["diagnostics"]["preservation_contract_candidate_sha256"]
    )
    Path(first["candidate_path"]).replace(path)

    wb = load_workbook(path)
    try:
        stats1 = wb[STATS1_SHEET]
        label_signature_after = {
            row: _font_alignment_signature(stats1.cell(row, 1))
            for row in range(1, stats1.max_row + 1)
            if stats1.cell(row, 1).value not in (None, "")
        }
        assert label_signature_after == label_signature_before
        assert {
            (row, col): _border_signature(stats1.cell(row, col))
            for row in range(1, stats1.max_row + 1)
            for col in range(1, 5)
        } == stats1_borders_before
        assert all(
            _cell_fill_rgb(stats1.cell(row, 1)) == ""
            for row in mjw._stats1_semantic_row_policies(stats1)
        )

        market_cols = mjw._stats1_market_columns(stats1)
        policies = mjw._stats1_semantic_row_policies(stats1)
        for row, (kind, semantic, _section) in policies.items():
            for market, col in market_cols.items():
                cell = stats1.cell(row, col)
                if isinstance(cell.value, str) and cell.value:
                    expected_format = "General"
                elif kind == "commission":
                    expected_format = (
                        "General"
                        if market == "overall"
                        else mjw._currency_number_format(
                            "AUD" if market == "fx" else "USDT"
                        )
                    )
                else:
                    expected_format = (
                        mjw.SEMANTIC_FORMAT_POLICY.get(kind) or "General"
                    )
                assert cell.number_format == expected_format, (
                    cell.coordinate,
                    kind,
                    cell.value,
                )
                expected_fill = ""
                if cell.value not in (None, ""):
                    if semantic == "profit":
                        expected_fill = PROFIT_FILL
                    elif semantic == "loss":
                        expected_fill = LOSS_FILL
                    elif semantic == "auto":
                        numeric = mjw._as_float(cell.value)
                        if numeric is not None and numeric != 0:
                            expected_fill = (
                                PROFIT_FILL if numeric > 0 else LOSS_FILL
                            )
                assert _cell_fill_rgb(cell) == expected_fill, (
                    cell.coordinate,
                    kind,
                    semantic,
                    cell.value,
                )
                assert cell.font.bold is False
                assert cell.font.italic is False

        assert all(stats1.cell(43, col).number_format == "0.00%" for col in range(2, 5))
        assert all(stats1.cell(46, col).number_format == "0.00%" for col in range(2, 5))
        assert all(stats1.cell(55, col).number_format == '0.000"R"' for col in range(2, 5))
        assert stats1["B55"].value == pytest.approx(1.2)
        assert all(_cell_fill_rgb(stats1.cell(49, col)) == "" for col in range(1, 5))
        assert all(stats1.cell(49, col).font.bold is False for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(row, col)) != PROFIT_FILL for row in range(63, 69) for col in range(2, 5))
        assert all(stats1.cell(row, col).number_format == "0" for row in (76, 78, 79) for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(84, col)) == PROFIT_FILL for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(85, col)) == LOSS_FILL for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(86, col)) == "" for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(93, col)) == "" for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(94, col)) == "" for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(95, col)) == PROFIT_FILL for col in range(2, 5))
        assert all(_cell_fill_rgb(stats1.cell(96, col)) == LOSS_FILL for col in range(2, 5))

        for row in range(122, 126):
            assert stats1.cell(row, 2).value is None
            assert stats1.cell(row, 2).number_format == "General"
            assert _cell_fill_rgb(stats1.cell(row, 2)) == ""
            assert "AUD" in stats1.cell(row, 3).number_format
            assert _cell_fill_rgb(stats1.cell(row, 3)) == LOSS_FILL
            assert "USDT" in stats1.cell(row, 4).number_format
            assert "#" in stats1.cell(row, 4).number_format
            assert _cell_fill_rgb(stats1.cell(row, 4)) == LOSS_FILL
        assert stats1["C122"].value == pytest.approx(0.01)
        assert stats1["D122"].value == pytest.approx(0.00187644)

        drawdown_pct_rows = [127, 130, 131]
        assert any(
            stats1.cell(row, col).value not in (None, "")
            for row in drawdown_pct_rows
            for col in range(2, 5)
        )
        for row in drawdown_pct_rows:
            for col in range(2, 5):
                cell = stats1.cell(row, col)
                assert cell.number_format == "0.00%"
                assert _cell_fill_rgb(cell) == (
                    LOSS_FILL if cell.value not in (None, "") else ""
                )
        for row in (126, 128, 129, 132, 133):
            assert all(
                _cell_fill_rgb(stats1.cell(row, col)) == ""
                for col in range(2, 5)
            )
        manual_formulas = [
            formula
            for rules in stats1.conditional_formatting._cf_rules.values()
            for rule in rules
            for formula in (getattr(rule, "formula", None) or [])
        ]
        assert "E20=5" in manual_formulas
        assert any(
            "E20" in str(validation.sqref)
            for validation in stats1.data_validations.dataValidation
        )

        assert wb.active.title == "2021"
        assert [
            sheet.title
            for sheet in wb.worksheets
            if bool(sheet.sheet_view.tabSelected)
        ] == ["2021"]
        sim = wb[sim_name]
        assert sim["N200"].value == "manual sentinel"
        assert sim["N200"].comment.text == "keep this comment"
        assert sim["N200"].hyperlink.target == (
            "https://example.invalid/manual-sentinel"
        )
        assert "N200:O200" in {str(item) for item in sim.merged_cells.ranges}
        assert sim.column_dimensions["N"].width == pytest.approx(27.25)
        assert sim.row_dimensions[200].height == pytest.approx(31.5)
        assert wb[REPORT_YEARLY_SHEET].freeze_panes == "B5"
        assert wb[REPORT_YEARLY_SHEET].column_dimensions["A"].width == pytest.approx(37.25)
        assert wb[REPORT_YEARLY_SHEET].row_dimensions[2].height == pytest.approx(23.125)

        stats1_for_templates = wb[STATS1_SHEET]
        for sheet_name in report_names:
            report = wb[sheet_name]
            spec_rows = mjw._report_spec_rows(report)
            assert len(spec_rows) == len(mjw._REPORT_SPECS)
            for spec_index, (row, (label, _key, kind, semantic)) in enumerate(spec_rows):
                label_cell = report.cell(row, 1)
                assert _cell_fill_rgb(label_cell) == ""
                template = mjw._stats1_label_template_for_report(
                    stats1_for_templates,
                    spec_index=spec_index,
                    label=label,
                )
                assert template is not None
                assert mjw._contract_xml(label_cell.font) == mjw._contract_xml(
                    template.font
                )
                label_alignment = copy(label_cell.alignment)
                template_alignment = copy(template.alignment)
                label_alignment.horizontal = None
                template_alignment.horizontal = None
                assert mjw._contract_xml(label_alignment) == mjw._contract_xml(
                    template_alignment
                )
                assert label_cell.alignment.horizontal == "left"
                effective_semantic = mjw._effective_semantic_fill(kind, semantic)
                for col in range(2, report.max_column + 1):
                    cell = report.cell(row, col)
                    if isinstance(cell.value, str) and cell.value:
                        expected_format = "General"
                    elif kind == "commission":
                        expected_format = (
                            cell.number_format
                            if cell.value not in (None, "")
                            else "General"
                        )
                    else:
                        expected_format = (
                            mjw.SEMANTIC_FORMAT_POLICY.get(kind) or "General"
                        )
                    assert cell.number_format == expected_format
                    expected_fill = ""
                    if cell.value not in (None, ""):
                        if effective_semantic == "profit":
                            expected_fill = PROFIT_FILL
                        elif effective_semantic == "loss":
                            expected_fill = LOSS_FILL
                        elif effective_semantic == "auto":
                            numeric = mjw._as_float(cell.value)
                            if numeric is not None and numeric != 0:
                                expected_fill = (
                                    PROFIT_FILL if numeric > 0 else LOSS_FILL
                                )
                    assert _cell_fill_rgb(cell) == expected_fill

            rows_by_index = {
                index: row
                for index, (row, _spec) in enumerate(spec_rows)
            }
            for start_index, end_index in mjw._REPORT_GROUP_SPEC_RANGES:
                grouped_rows = [
                    rows_by_index[index]
                    for index in range(start_index, end_index + 1)
                ]
                start_row = 1 if start_index == 0 else min(grouped_rows)
                end_row = max(grouped_rows)
                assert report.cell(start_row, 1).border.left.style == "medium"
                assert report.cell(start_row, 1).border.top.style == "medium"
                assert report.cell(end_row, 1).border.bottom.style == "medium"
                assert report.cell(start_row, report.max_column).border.right.style == "medium"
            trailing_rows = mjw._report_trailing_blank_rows(report)
            assert trailing_rows
            for row in trailing_rows:
                for col in range(1, report.max_column + 1):
                    cell = report.cell(row, col)
                    assert cell.number_format == "General"
                    assert _cell_fill_rgb(cell) == ""
                    assert all(
                        side is None or side.style is None
                        for side in (
                            cell.border.left,
                            cell.border.right,
                            cell.border.top,
                            cell.border.bottom,
                        )
                    )

        report_2026 = wb["2026"]
        month_cols = {
            str(report_2026.cell(1, col).value): col
            for col in range(2, report_2026.max_column + 1)
        }
        commission_rows = {
            spec[0]: row
            for row, spec in mjw._report_spec_rows(report_2026)
            if spec[2] == "commission"
        }
        for row in commission_rows.values():
            assert "AUD" in report_2026.cell(row, month_cols["May"]).number_format
            assert _cell_fill_rgb(report_2026.cell(row, month_cols["May"])) == LOSS_FILL
            assert "USDT" in report_2026.cell(row, month_cols["June"]).number_format
            assert "#" in report_2026.cell(row, month_cols["June"]).number_format
            assert _cell_fill_rgb(report_2026.cell(row, month_cols["June"])) == LOSS_FILL
    finally:
        wb.close()

    first_fingerprint = _workbook_semantic_idempotence_fingerprint(path)
    second = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert second["ok"] is True
    assert second["diagnostics"]["preservation_contract_verified"] is True
    assert second["diagnostics"]["managed_statistics_presentation_sha256"] == (
        first["diagnostics"]["managed_statistics_presentation_sha256"]
    )
    Path(second["candidate_path"]).replace(path)
    assert _workbook_semantic_idempotence_fingerprint(path) == first_fingerprint


def test_incremental_cell_signature_accepts_only_presence_only_default_blanks() -> None:
    before = Workbook()
    after = Workbook()
    after.active["A1"]

    before_signature = mjw._incremental_workbook_cell_signature(before)
    after_signature = mjw._incremental_workbook_cell_signature(after)
    assert mjw._incremental_workbook_cell_signature_differences(
        before_signature, after_signature
    ) == []

    def value_change(cell) -> None:
        cell.value = "meaningful"

    def formula_change(cell) -> None:
        cell.value = "=1+1"

    def style_change(cell) -> None:
        cell.font = Font(bold=True)

    def hyperlink_change(cell) -> None:
        cell.hyperlink = "https://example.invalid/chart"

    def comment_change(cell) -> None:
        cell.comment = Comment("meaningful", "Codex")

    for mutate in (
        value_change,
        formula_change,
        style_change,
        hyperlink_change,
        comment_change,
    ):
        changed = Workbook()
        mutate(changed.active["A1"])
        differences = mjw._incremental_workbook_cell_signature_differences(
            before_signature,
            mjw._incremental_workbook_cell_signature(changed),
        )
        assert differences == [{
            "sheet": "Sheet",
            "cell": "A1",
            "changed_fields": ["presence"],
        }]

    merged = Workbook()
    merged.active.merge_cells("A1:B1")
    assert mjw._incremental_workbook_cell_signature_differences(
        before_signature,
        mjw._incremental_workbook_cell_signature(merged),
    )


def test_trade_number_allocation_folder_creation_test_exclusion_and_incremental_idempotency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forex_root = tmp_path / "charts" / "FOREX"
    crypto_root = tmp_path / "charts" / "CRYPTO"
    (forex_root / "2025" / "F010 EURUSD").mkdir(parents=True)
    (crypto_root / "2025" / "C030 BTC").mkdir(parents=True)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex_root))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(crypto_root))
    mjw._TRADE_FOLDER_INDEX_CACHE.clear()

    snapshot = sample_snapshot()
    snapshot["items"][0]["trade_number"] = "F10"
    snapshot["items"][1]["trade_number"] = "C030"
    new_fx = {
        "id": "number-new-fx", "row_type": "trade", "account": "OANDA DEMO",
        "asset_class": "fx", "symbol": "GBP_USD", "side": "BUY",
        "open_time": "2026-02-02T01:00:00+10:00", "close_time": "2026-02-02T02:00:00+10:00",
        "qty": 1, "entry_price": 1.2, "exit_price": 1.21, "net_profit": 1,
    }
    new_crypto = {
        "id": "number-new-crypto", "row_type": "trade", "account": "Bybit Demo",
        "asset_class": "crypto", "symbol": "ETHUSDT", "side": "SELL",
        "open_time": "2026-01-01T01:00:00+10:00", "close_time": "2026-01-01T02:00:00+10:00",
        "qty": 1, "entry_price": 100, "exit_price": 99, "net_profit": 1,
    }
    test_trade = {
        "id": "number-test", "row_type": "trade", "account": "Bybit Demo",
        "asset_class": "crypto", "symbol": "SOLUSDT", "side": "BUY",
        "open_time": "2026-01-03T01:00:00+10:00", "close_time": "2026-01-03T02:00:00+10:00",
        "qty": 1, "entry_price": 10, "exit_price": 11, "net_profit": 1,
        "is_test_trade": True,
    }
    snapshot["items"].extend([new_fx, new_crypto, test_trade])
    workbook = tmp_path / "Trading Journal.xlsx"
    build_master_journal_workbook(snapshot, workbook)

    before = load_workbook(workbook)
    before_sheetnames = list(before.sheetnames)
    before_stats_value = before[STATS1_SHEET]["A1"].value
    before_merges = {name: tuple(map(str, before[name].merged_cells.ranges)) for name in before.sheetnames}
    before.close()

    first = mjw.reconcile_missing_trade_numbers_in_workbook(workbook, dry_run=False)
    assert first["ok"] is True
    assert first["candidate_verified_before_replace"] is True
    assignments = {item["row_id"]: item for item in first["assignments"]}
    assert assignments["number-new-fx"]["trade_number"] == "F11"
    assert assignments["number-new-crypto"]["trade_number"] == "C31"
    assert "number-test" not in assignments
    assert (forex_root / "2026" / "F11 GBPUSD").is_dir()
    assert (crypto_root / "2026" / "C31 ETH").is_dir()

    wb = load_workbook(workbook)
    ws = wb[mjw.TRADE_LOG_SHEET]
    headers = _trade_log_header_map(ws)
    by_id = {str(ws.cell(row, headers["Row ID"]).value or ""): row for row in range(TRADE_LOG_DATA_START_ROW, ws.max_row + 1)}
    assert ws.cell(by_id["number-new-fx"], headers[TRADE_NUMBER_HEADER]).value == "F11"
    crypto_cell = ws.cell(by_id["number-new-crypto"], headers[TRADE_NUMBER_HEADER])
    assert crypto_cell.value == "C31"
    assert crypto_cell.number_format == "@"
    assert crypto_cell.hyperlink and "C31%20ETH" in crypto_cell.hyperlink.target
    assert ws.cell(by_id["number-test"], headers[TRADE_NUMBER_HEADER]).value in (None, "")
    assert list(wb.sheetnames) == before_sheetnames
    assert wb[STATS1_SHEET]["A1"].value == before_stats_value
    assert {name: tuple(map(str, wb[name].merged_cells.ranges)) for name in wb.sheetnames} == before_merges
    wb.close()

    second = mjw.reconcile_missing_trade_numbers_in_workbook(workbook, dry_run=True)
    assert second["assigned_count"] == 0
    assert len(list((forex_root / "2026").glob("F11*"))) == 1
    assert len(list((crypto_root / "2026").glob("C31*"))) == 1

def _job3_snapshot(rows):
    trade_rows = [row for row in rows if row.get("row_type", "trade") == "trade"]
    active_count = sum(not bool(row.get("is_test_trade")) for row in trade_rows)
    return {
        "updated_at": "2026-10-06T00:00:00Z",
        "items": rows,
        "stats": {
            "totals": {"trades": active_count},
            "groups": {},
        },
        "balances": [],
    }


def _job3_trade(trade_id, symbol, asset_class, date, result_pct, r_multiple, stop_pct, duration,
                *, is_test_trade=False, row_type="trade"):
    return {
        "id": trade_id,
        "row_type": row_type,
        "symbol": symbol,
        "asset_class": asset_class,
        "side": "BUY",
        "open_time": f"{date}T00:00:00Z",
        "close_time": f"{date}T01:00:00Z",
        "entry_price": 100.0,
        "exit_price": 100.0 * (1.0 + result_pct / 100.0),
        "stop_loss": 100.0 * (1.0 - stop_pct / 100.0),
        "take_profit": 102.0,
        "net_profit": result_pct,
        "result_pct": result_pct,
        "r_multiple": r_multiple,
        "trade_duration_seconds": duration,
        "is_test_trade": is_test_trade,
    }


def _job3_label_row(ws, label):
    return next(
        row for row in range(1, ws.max_row + 1)
        if str(ws.cell(row, 1).value or "").strip() == label
    )


def _job3_inline_number(value):
    text = str(value).split(" - ", 1)[0]
    return float(text.removesuffix("%").removesuffix("R"))


def test_loser_extrema_show_max_most_lost_min_least_lost_on_generated_sheets(tmp_path: Path):
    rows = [
        _job3_trade("fx-deep", "EURUSD", "fx", "2026-01-01", -2.17, -2.0, 1.25, 600),
        _job3_trade("fx-small", "EURUSD", "fx", "2026-01-02", -0.01, -0.25, 0.50, 300),
        _job3_trade("fx-win", "EURUSD", "fx", "2026-01-03", 0.01, 0.5, 0.25, 900),
        _job3_trade("crypto-deep", "BTCUSDT", "crypto", "2026-01-04", -1.5, -1.5, 3.0, 800),
        _job3_trade("crypto-small", "BTCUSDT", "crypto", "2026-01-05", -0.4, -0.2, 4.0, 400),
    ]
    output = tmp_path / "job3-generated.xlsx"
    build_master_journal_workbook(
        _job3_snapshot(rows), output, publish_recommendation_assets=False
    )
    wb = load_workbook(output)
    try:
        stats = wb[STATS1_SHEET]
        columns = mjw._stats1_market_columns(stats)
        for market, expected_max, expected_max_source, expected_min, expected_min_source, max_r, max_r_src, min_r, min_r_src in (
            ("overall", -2.17, "EURUSD 2026-01-01", -0.01, "EURUSD 2026-01-02", -2.0, "EURUSD 2026-01-01", -0.2, "BTCUSDT 2026-01-05"),
            ("fx", -2.17, "EURUSD 2026-01-01", -0.01, "EURUSD 2026-01-02", -2.0, "EURUSD 2026-01-01", -0.25, "EURUSD 2026-01-02"),
            ("crypto", -1.5, "BTCUSDT 2026-01-04", -0.4, "BTCUSDT 2026-01-05", -1.5, "BTCUSDT 2026-01-04", -0.2, "BTCUSDT 2026-01-05"),
        ):
            col = columns[market]
            assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Max loss %"), col).value) == pytest.approx(expected_max)
            assert expected_max_source in stats.cell(_job3_label_row(stats, "Max loss %"), col).value
            assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Min loss %"), col).value) == pytest.approx(expected_min)
            assert expected_min_source in stats.cell(_job3_label_row(stats, "Min loss %"), col).value
            assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Max R loss"), col).value) == pytest.approx(max_r)
            assert max_r_src in stats.cell(_job3_label_row(stats, "Max R loss"), col).value
            assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Min R loss"), col).value) == pytest.approx(min_r)
            assert min_r_src in stats.cell(_job3_label_row(stats, "Min R loss"), col).value
        assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Max win %"), columns["fx"]).value) == pytest.approx(0.01)
        assert _job3_inline_number(stats.cell(_job3_label_row(stats, "Min stop %"), columns["fx"]).value) == pytest.approx(0.25)
        assert stats.cell(_job3_label_row(stats, "Min duration"), columns["fx"]).value.startswith("5M")

        for sheet_name, header, col in ((REPORT_YEARLY_SHEET, 2026, 2), ("2026", "January", 2)):
            ws = wb[sheet_name]
            period_col = next(c for c in range(2, ws.max_column + 1) if ws.cell(1, c).value == header)
            for label, expected in (("Max loss %", -2.17), ("Max R loss", -2.0), ("Losers max result %", -2.17), ("Losers min result %", -0.01), ("Losers max R", -2.0), ("Losers min R", -0.2)):
                cell = ws.cell(_job3_label_row(ws, label), period_col)
                numeric = _job3_inline_number(cell.value)
                assert numeric == pytest.approx(expected)
            assert "EURUSD 2026-01-01" in ws.cell(_job3_label_row(ws, "Max loss %"), period_col).value
            assert "EURUSD 2026-01-02" in ws.cell(_job3_label_row(ws, "Losers min result %"), period_col).value
    finally:
        wb.close()


def test_loser_extrema_refresh_repairs_existing_cells_preserves_layout_and_is_idempotent(tmp_path: Path):
    rows = [
        _job3_trade("fx-deep", "EURUSD", "fx", "2026-01-01", -2.17, -2.0, 1.25, 600),
        _job3_trade("fx-small", "EURUSD", "fx", "2026-01-02", -0.01, -0.25, 0.50, 300),
        _job3_trade("fx-win", "EURUSD", "fx", "2026-01-03", 0.01, 0.5, 0.25, 900),
    ]
    snapshot = _job3_snapshot(rows)
    path = tmp_path / "job3-refresh.xlsx"
    build_master_journal_workbook(snapshot, path, publish_recommendation_assets=False)
    wb = load_workbook(path)
    stats = wb[STATS1_SHEET]
    yearly = wb[REPORT_YEARLY_SHEET]
    for ws in (stats, yearly, wb["2026"]):
        col = 2
        if ws.title == STATS1_SHEET:
            ws.cell(_job3_label_row(ws, "Max loss %"), col).value = "-0.01% - EURUSD 2026-01-02"
            ws.cell(_job3_label_row(ws, "Min loss %"), col).value = "-2.17% - EURUSD 2026-01-01"
            ws.cell(_job3_label_row(ws, "Max R loss"), col).value = "-0.250R - EURUSD 2026-01-02"
            ws.cell(_job3_label_row(ws, "Min R loss"), col).value = "-2.000R - EURUSD 2026-01-01"
        else:
            for label, value in (("Losers max result %", "-0.01% - EURUSD 2026-01-02"), ("Losers min result %", "-2.17% - EURUSD 2026-01-01"), ("Losers max R", "-0.250R - EURUSD 2026-01-02"), ("Losers min R", "-2.000R - EURUSD 2026-01-01")):
                ws.cell(_job3_label_row(ws, label), col).value = value
    stats["Z99"] = "=1+1"
    stats["Z98"] = "presentation sentinel"
    stats["Z98"]._style = copy(stats["B2"]._style)
    stats["Z98"].number_format = "0.0000%"
    stats.row_dimensions[99].height = 27
    stats.column_dimensions["Z"].width = 33
    wb.save(path)
    wb.close()

    def refresh():
        result = update_master_journal_workbook_data_only(
            path, snapshot, preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True
        Path(result["candidate_path"]).replace(path)

    refresh()
    wb = load_workbook(path)
    try:
        stats = wb[STATS1_SHEET]
        assert "EURUSD 2026-01-01" in stats.cell(_job3_label_row(stats, "Max loss %"), 2).value
        assert "EURUSD 2026-01-02" in stats.cell(_job3_label_row(stats, "Min loss %"), 2).value
        assert "EURUSD 2026-01-01" in stats.cell(_job3_label_row(stats, "Max R loss"), 2).value
        assert "EURUSD 2026-01-02" in stats.cell(_job3_label_row(stats, "Min R loss"), 2).value
        assert stats["Z99"].value == "=1+1"
        assert stats["Z98"].number_format == "0.0000%"
        assert stats.row_dimensions[99].height == 27
        assert stats.column_dimensions["Z"].width == 33
        assert wb[STATS1_SHEET].freeze_panes == "B2"
        assert wb.sheetnames.index(REPORT_YEARLY_SHEET) < wb.sheetnames.index("2026")
        first_values = tuple(
            (sheet, label, wb[sheet].cell(_job3_label_row(wb[sheet], label), 2).value)
            for sheet in (STATS1_SHEET, REPORT_YEARLY_SHEET, "2026")
            for label in (("Max loss %", "Min loss %", "Max R loss", "Min R loss") if sheet == STATS1_SHEET else ("Max loss %", "Max R loss", "Losers max result %", "Losers min result %", "Losers max R", "Losers min R"))
        )
    finally:
        wb.close()
    refresh()
    wb = load_workbook(path)
    try:
        second_values = tuple(
            (sheet, label, wb[sheet].cell(_job3_label_row(wb[sheet], label), 2).value)
            for sheet in (STATS1_SHEET, REPORT_YEARLY_SHEET, "2026")
            for label in (("Max loss %", "Min loss %", "Max R loss", "Min R loss") if sheet == STATS1_SHEET else ("Max loss %", "Max R loss", "Losers max result %", "Losers min result %", "Losers max R", "Losers min R"))
        )
        assert second_values == first_values
        assert wb[STATS1_SHEET]["Z99"].value == "=1+1"
    finally:
        wb.close()


def test_loser_extrema_exclude_non_losses_clear_stale_values_and_keep_sources_consistent(tmp_path: Path):
    rows = [
        _job3_trade("tie-b", "BBBUSD", "fx", "2026-02-02", -0.5, 0.75, 1, 60),
        _job3_trade("tie-a", "AAAUSD", "fx", "2026-02-01", -0.5, None, 2, 120),
        _job3_trade("deep", "CCCUSD", "fx", "2026-02-03", -1.0, float("nan"), 3, 180),
        _job3_trade("winner", "DDDUSD", "fx", "2026-02-04", 0.01, 0.5, 4, 240),
        _job3_trade("flat", "EEEUSD", "fx", "2026-02-05", 0.0, 0.0, 5, 300),
        _job3_trade("test-loss", "FFFUSD", "fx", "2026-02-06", -9.0, -9.0, 6, 360, is_test_trade=True),
        _job3_trade("cash-loss", "GGGUSD", "fx", "2026-02-07", -8.0, -8.0, 7, 420, row_type="cashflow"),
    ]
    metrics = mjw._dashboard_extended_metrics(rows, {})["overall"]
    assert metrics["min_result_pct_losers"] == -1.0
    assert metrics["max_result_pct_losers"] == -0.5
    sources = metrics["metric_sources"]
    assert sources["min_result_pct_losers"]["symbol"] == "CCCUSD"
    assert sources["max_result_pct_losers"]["symbol"] == "AAAUSD"
    assert metrics["min_r_multiple_losers"] is None
    assert metrics["max_r_multiple_losers"] is None
    rows[1]["r_multiple"] = -0.25
    metrics = mjw._dashboard_extended_metrics(rows, {})["overall"]
    assert metrics["min_r_multiple_losers"] == -0.25
    assert metrics["max_r_multiple_losers"] == -0.25
    assert metrics["metric_sources"]["min_r_multiple_losers"]["symbol"] == "AAAUSD"
    assert metrics["metric_sources"]["max_r_multiple_losers"]["symbol"] == "AAAUSD"
    winners_only = [_job3_trade("only-win", "EURUSD", "fx", "2026-03-01", 0.01, 0.2, 1, 60)]
    no_loss_metrics = mjw._dashboard_extended_metrics(winners_only, {})["overall"]
    assert no_loss_metrics["min_result_pct_losers"] is None
    assert no_loss_metrics["max_result_pct_losers"] is None
    assert all(no_loss_metrics["metric_sources"][key] is None for key in mjw.LOSS_OUTCOME_EXTREMA_KEYS)

    # An authoritative refresh with no actual losers clears old generated values.
    stale_snapshot = _job3_snapshot(rows[:3])
    path = tmp_path / "job3-clear-stale.xlsx"
    build_master_journal_workbook(stale_snapshot, path, publish_recommendation_assets=False)
    wb = load_workbook(path)
    for sheet_name in (STATS1_SHEET, REPORT_YEARLY_SHEET, "2026"):
        ws = wb[sheet_name]
        for label in (("Max loss %", "Min loss %", "Max R loss", "Min R loss") if sheet_name == STATS1_SHEET else ("Max loss %", "Max R loss", "Losers max result %", "Losers min result %", "Losers max R", "Losers min R")):
            ws.cell(_job3_label_row(ws, label), 2).value = "-4.00% - OLDUSD 2026-01-01"
    wb.save(path)
    wb.close()
    authoritative_no_losses = _job3_snapshot([
        _job3_trade("win", "EURUSD", "fx", "2026-03-01", 0.01, 0.2, 1, 60),
        _job3_trade("flat", "AUDUSD", "fx", "2026-03-02", 0.0, 0.0, 1, 60),
        _job3_trade("test", "BTCUSDT", "crypto", "2026-03-03", -5.0, -5.0, 1, 60, is_test_trade=True),
        _job3_trade("cash", "BTCUSDT", "crypto", "2026-03-04", -6.0, -6.0, 1, 60, row_type="cashflow"),
    ])
    result = update_master_journal_workbook_data_only(
        path, authoritative_no_losses, preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert result["ok"] is True
    Path(result["candidate_path"]).replace(path)
    wb = load_workbook(path)
    try:
        for sheet_name in (STATS1_SHEET, REPORT_YEARLY_SHEET, "2026"):
            ws = wb[sheet_name]
            for label in (("Max loss %", "Min loss %", "Max R loss", "Min R loss") if sheet_name == STATS1_SHEET else ("Max loss %", "Max R loss", "Losers max result %", "Losers min result %", "Losers max R", "Losers min R")):
                assert ws.cell(_job3_label_row(ws, label), 2).value in (None, "")
    finally:
        wb.close()


def test_journal_decimal_text_rounds_nearest_with_units_and_preserves_sources():
    from decimal import Decimal

    values = [
        ("0.00038475834753", "0.00038%"),
        ("4.689345", "4.69%"),
        ("4.680001", "4.68%"),
        ("0.000000344535", "0.00000034%"),
        ("-4.689345", "-4.69%"),
        ("-0.00038475834753", "-0.00038%"),
        ("4.68", "4.68%"),
        ("0", "0.00%"),
        ("0.9999", "1.00%"),
        ("0.09999", "0.100%"),
        ("0.000000000000000000000000384", "0.00000000000000000000000038%"),
    ]
    for raw, expected in values:
        assert mjw._format_decimal_presentation(Decimal(raw), suffix="%") == expected

    assert mjw._format_decimal_presentation(
        Decimal("0.000038475834753"), suffix="%", excel_fraction_to_points=True
    ) == "0.0038%"
    assert mjw._format_decimal_presentation(Decimal("-0.25"), suffix="R") == "-0.25R"
    assert mjw._format_stop_pct_value(Decimal("-0.00038475834753")) == "-0.00038%"
    assert mjw._format_stop_gap_value(Decimal("0.00038475834753")) == "0.00038 pp"
    assert mjw._format_pnl_calendar_month_cell(0.00038475834753, 2, 0.000038475834753, 2) == "0.00038%, +0.000038R, 2 trades"
    assert mjw._format_pnl_calendar_month_cell(float("nan"), 1, 0.0, 0) == ""
    assert mjw._format_inline_metric_value(None, "pct") == ""
    assert mjw._format_inline_metric_value(float("inf"), "r") == ""
    assert mjw._format_inline_metric_value(
        "0.00038475834753", "pct", {"symbol": "BTCUSDT", "date": "2026-05-02"}
    ) == "0.00038% - BTCUSDT 2026-05-02"
    assert mjw._format_inline_metric_value(
        "-0.00038475834753", "r", {"symbol": "EURUSD", "date": "2026-05-01"}
    ) == "-0.00038R - EURUSD 2026-05-01"
    assert mjw._format_target_r_text("2") == "2.00R"
    assert mjw._target_r_bucket_label(2.0, 0.25) == "2.0R-2.25R"
    assert mjw._report_cell_value(
        {"fees": {"AUD": Decimal("1234.567"), "USDT": Decimal("0.000000344535")} },
        "fees",
        "commission",
    ) == "AUD 1,234.57 / USDT 0.00000034"

    stop_observations = [
        {
            "label": "EURUSD 2026-05-01 tiny-stop",
            "symbol": "EURUSD",
            "date": "2026-05-01",
            "id": "tiny-stop",
            "outcome": "winner",
            "value": Decimal("0.00038475834753"),
            "context": "original stop distance",
        },
        {
            "label": "BTCUSDT 2026-05-02 small-stop",
            "symbol": "BTCUSDT",
            "date": "2026-05-02",
            "id": "small-stop",
            "outcome": "loser",
            "value": Decimal("0.000000344535"),
            "context": "original stop distance",
        },
    ]
    raw_observations = deepcopy(stop_observations)
    stop_payload = {
        STOP_RECOMMENDATION_HEADER: "Decrease stop — Recommended: 4.680001%",
        "stop_recommendation": "Decrease stop — Recommended: 4.680001%",
        "stop_loss_recommended_pct": Decimal("4.680001"),
        "eligible_stop_loss_wins": 1,
        "eligible_stop_loss_losses": 1,
        "stop_loss_excluded_reasons": {},
    }
    raw_payload = deepcopy(stop_payload)
    stop_html = mjw._recommendation_chart_html(
        scope_label="Overall",
        metric="stop",
        payload=stop_payload,
        observations=stop_observations,
        excluded=[],
    )
    assert "data-recommended-value=\"4.680001\"" in stop_html
    assert "Recommended 4.68%" in stop_html
    assert "0.00038%" in stop_html and "0.00000034%" in stop_html
    assert "EURUSD 2026-05-01 tiny-stop: 0.00038% — winner" in stop_html
    assert "<td>0.00000034%</td>" in stop_html
    assert stop_observations == raw_observations
    assert stop_payload == raw_payload

    target_observations = [
        {
            "label": "ETHUSDT 2026-05-03 target",
            "symbol": "ETHUSDT",
            "date": "2026-05-03",
            "id": "target-1",
            "outcome": "winner",
            "value": Decimal("0.09999"),
            "context": "realized R",
        }
    ]
    target_payload = {
        TARGET_RECOMMENDATION_HEADER: "Increase target — Recommended: 0.09999R",
        "target_recommendation": "Increase target — Recommended: 0.09999R",
        "target_r_recommended": Decimal("0.09999"),
        "target_r_distribution": {"0.0R-0.25R": 1},
    }
    target_html = mjw._recommendation_chart_html(
        scope_label="Crypto",
        metric="target",
        payload=target_payload,
        observations=target_observations,
        excluded=[],
    )
    assert "Recommended 0.100R" in target_html
    assert "ETHUSDT 2026-05-03 target: 0.100R — winner" in target_html
    assert "0.00R-0.25R" in target_html
    assert list(target_payload["target_r_distribution"]) == ["0.0R-0.25R"]


def test_journal_numeric_formats_use_display_units_without_changing_values():
    from decimal import Decimal

    workbook = Workbook()
    sheet = workbook.active
    cases = (
        ("pct", Decimal("0.0000038475834753"), "0.00000%"),
        ("pct", Decimal("0.00000000344535"), "0.00000000%"),
        ("pct", Decimal("0.04680001"), "0.00%"),
        ("r", Decimal("0.00038475834753"), '0.00000"R"'),
        ("commission", Decimal("0.000000344535"), '#,##0.00000000 "USDT"'),
    )
    for index, (kind, original, expected_format) in enumerate(cases, 1):
        cell = sheet.cell(index, 1, original)
        mjw._apply_semantic_metric_policy(cell, kind=kind, currency="USDT")
        assert cell.value == original
        assert cell.number_format == expected_format
    assert mjw.adaptive_percent_number_format(Decimal("0.00000000000000000000000000344535")) == "0.0E+00%"
    assert mjw.adaptive_number_format(Decimal("0.000000000000000000000000344535")) == "0.0E+00"


def test_journal_decimal_text_refresh_preserves_numbers_formulas_balances_and_layout(
    tmp_path: Path,
    monkeypatch,
):
    import time

    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)
    snapshot = sample_snapshot()
    snapshot["items"][0]["result_pct"] = 0.00038475834753
    snapshot["items"][0]["commission"] = 2.5
    snapshot["items"] = [snapshot["items"][0]]
    snapshot["stats"] = {
        "totals": {},
        "groups": {
            "by_market": {"overall": {}, "fx": {}, "crypto": {}},
            "risk_expectancy": {},
            "duration": {},
            "leaders": {},
        },
        "by_instrument": [],
    }
    path = tmp_path / "decimal-text-preservation.xlsx"
    started = time.perf_counter()
    build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    print(f"fixture build: {time.perf_counter() - started:.2f}s")

    preparation_started = time.perf_counter()
    preparation = update_master_journal_workbook_data_only(
        path,
        snapshot,
        preserve_existing_layout=True,
        publish_recommendation_assets=False,
    )
    assert preparation["ok"] is True, preparation
    preparation_candidate = Path(preparation["candidate_path"])
    assert preparation_candidate.is_file()
    preparation_wb = load_workbook(preparation_candidate, data_only=False)
    try:
        assert STATS1_SHEET in preparation_wb.sheetnames
        assert "Trade Log" in preparation_wb.sheetnames
        assert any(
            cell.value == "0.00038% - EURUSD 2026-05-01"
            for ws in preparation_wb.worksheets
            for cell in ws._cells.values()
        )
        prepared_sheet_order = list(preparation_wb.sheetnames)
    finally:
        preparation_wb.close()
    preparation_candidate.replace(path)
    print(f"baseline preparation refresh: {time.perf_counter() - preparation_started:.2f}s")

    wb = load_workbook(path, data_only=False)
    stats1 = wb[STATS1_SHEET]
    authored_cell = stats1["B26"]
    authored_cell.font = Font(name="Calibri", size=11, bold=True, italic=True, color="123456")
    authored_cell.fill = PatternFill("solid", fgColor="ABCDEF")
    authored_cell.number_format = '0.0000" authored"'
    label_link = stats1["A26"]
    assert label_link.value not in (None, "")
    label_link_target = "https://example.invalid/job7b-manual-label"
    label_link.hyperlink = label_link_target
    wb.calculation.calcMode = "auto"
    wb.calculation.fullCalcOnLoad = True

    # Replace only generated display strings with their former precision;
    # source identity remains intact and the refresh must regenerate the text.
    source_suffix = " - EURUSD 2026-05-01"
    source_text_cells = [
        (ws.title, cell.coordinate, cell.value)
        for ws in wb.worksheets
        for cell in ws._cells.values()
        if isinstance(cell.value, str)
        and cell.value.startswith("0.00038%")
        and cell.value.endswith(source_suffix)
    ]
    assert source_text_cells
    source_sheet, source_coordinate, source_text = source_text_cells[0]
    wb[source_sheet][source_coordinate] = "0.00%" + source_text[len("0.00038%"):]
    wb["P&L Calendar"]["B6"] = "0.00%, 1 trade"
    wb.save(path)
    wb.close()
    formula = "=ROUND(2.499,1)"
    formula_coordinate = _install_trade_log_formula_cache(
        path,
        "t1",
        "Commission",
        formula,
        2.5,
    )

    def capture(path_value: Path):
        formula_wb = load_workbook(path_value, data_only=False)
        value_wb = load_workbook(path_value, data_only=True)
        try:
            numeric_values = {
                (ws.title, cell.coordinate): (type(cell.value).__name__, cell.value, cell.number_format)
                for ws in formula_wb.worksheets
                for cell in ws._cells.values()
                if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool)
            }
            formulas = {
                (ws.title, cell.coordinate): cell.value
                for ws in formula_wb.worksheets
                for cell in ws._cells.values()
                if cell.data_type == "f"
            }
            trade_log = formula_wb["Trade Log"]
            trade_headers = _trade_log_header_map(trade_log)
            balance_columns = [
                col for header, col in trade_headers.items()
                if "balance" in header.casefold()
            ]
            balances = {
                ("Trade Log", trade_log.cell(row, col).coordinate): (
                    trade_log.cell(row, col).value,
                    trade_log.cell(row, col).number_format,
                )
                for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
                for col in balance_columns
                if isinstance(trade_log.cell(row, col).value, (int, float))
            }
            stats2 = formula_wb[STATS2_SHEET]
            stats2_headers = {
                str(stats2.cell(2, col).value or ""): col
                for col in range(1, stats2.max_column + 1)
            }
            balance_col = stats2_headers.get("Balance")
            if balance_col:
                balances.update({
                    (STATS2_SHEET, stats2.cell(row, balance_col).coordinate): (
                        stats2.cell(row, balance_col).value,
                        stats2.cell(row, balance_col).number_format,
                    )
                    for row in range(3, stats2.max_row + 1)
                    if isinstance(stats2.cell(row, balance_col).value, (int, float))
                })
            style = (
                mjw._contract_xml(formula_wb[STATS1_SHEET]["B26"].font),
                mjw._contract_xml(formula_wb[STATS1_SHEET]["B26"].fill),
                formula_wb[STATS1_SHEET]["B26"].number_format,
            )
            contract = mjw._workbook_preservation_contract(formula_wb)
            trade_log_row = _trade_log_row_by_id(formula_wb["Trade Log"], "t1")
            trade_log_formula_cell = formula_wb["Trade Log"].cell(
                trade_log_row, _header_col(formula_wb["Trade Log"], "Commission")
            )
            assert trade_log_formula_cell.coordinate == formula_coordinate
            formula_cache = (
                trade_log_formula_cell.value,
                value_wb["Trade Log"][formula_coordinate].value,
            )
            generated_source_text = formula_wb[source_sheet][source_coordinate].value
            calendar_text = formula_wb["P&L Calendar"]["B6"].value
            calculation = mjw._workbook_calculation_signature(path_value)
            chart_parts = _chart_ooxml_parts(path_value)
            chart_relationships = _chart_relationship_signature(path_value)
            return (
                numeric_values, formulas, balances, style, contract,
                formula_cache, calendar_text, calculation, chart_parts,
                chart_relationships, generated_source_text,
            )
        finally:
            formula_wb.close()
            value_wb.close()

    initial = capture(path)
    assert initial[5] == (formula, 2.5)
    assert initial[6] == "0.00%, +1.20R, 1 trade"
    assert initial[10] == "0.00% - EURUSD 2026-05-01"
    assert initial[4]["sheet_order"] == prepared_sheet_order
    assert initial[4]["hyperlinks"][STATS1_SHEET]["A26"]["target"] == label_link_target

    def refresh_once():
        refresh_started = time.perf_counter()
        result = update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True, result
        diagnostics = result["diagnostics"]
        assert diagnostics["trade_log_formula_caches_transplanted"] == 1
        assert diagnostics["trade_log_formula_cache_candidate_verified"] is True
        assert not any(
            item.get("row_id") == "t1" and item.get("header") == "Commission"
            for item in diagnostics["trade_log_formula_cache_skipped"]
        )
        candidate = Path(result["candidate_path"])
        captured = capture(candidate)
        assert captured[5] == (formula, 2.5)
        assert captured[10] == "0.00038% - EURUSD 2026-05-01"
        candidate.replace(path)
        print(f"preservation refresh: {time.perf_counter() - refresh_started:.2f}s")
        return captured

    first = refresh_once()
    second = refresh_once()
    assert first == second
    for refreshed in (first, second):
        assert refreshed[0] == initial[0]
        assert refreshed[1] == initial[1]
        assert refreshed[2] == initial[2]
        assert refreshed[3] == initial[3]
        assert refreshed[4] == initial[4]
        assert refreshed[5] == (formula, 2.5)
        assert refreshed[6] == "0.00038%, +1.20R, 1 trade"
        assert refreshed[7] == initial[7]
        assert refreshed[8] == initial[8]
        assert refreshed[9] == initial[9]
        assert refreshed[10] == "0.00038% - EURUSD 2026-05-01"
    refreshed_wb = load_workbook(path, data_only=False)
    try:
        assert refreshed_wb[source_sheet][source_coordinate].value == (
            "0.00038% - EURUSD 2026-05-01"
        )
    finally:
        refreshed_wb.close()


def _job8_stats1_link_snapshot():
    snapshot = sample_snapshot()
    snapshot["items"] = [
        {
            "id": "fx-trade-1", "row_type": "trade", "trade_number": "F12",
            "symbol": "EURUSD", "asset_class": "fx", "side": "BUY",
            "account": "Pepperstone Demo", "currency": "AUD",
            "open_time": "2021-05-05T23:00:00Z", "close_time": "2021-05-06T00:00:00Z",
            "entry_price": 1.2, "exit_price": 1.212, "stop_loss": 1.19,
            "take_profit": 1.22, "result_pct": 1.0, "r_multiple": 0.8,
            "net_profit": 1.0, "commission": 0.2, "trade_duration_seconds": 3600,
        },
        {
            "id": "xtz-trade-a", "row_type": "trade", "trade_number": "C31",
            "symbol": "XTZUSDT", "asset_class": "crypto", "side": "BUY",
            "account": "Bybit Demo", "currency": "USDT",
            "open_time": "2021-05-06T01:00:00Z", "close_time": "2021-05-06T02:00:00Z",
            "entry_price": 10.0, "exit_price": 10.2, "stop_loss": 9.9,
            "take_profit": 10.3, "result_pct": 2.0, "r_multiple": 1.5,
            "net_profit": 2.0, "commission": 0.03, "trade_duration_seconds": 60,
        },
        {
            "id": "xtz-trade-b", "row_type": "trade", "trade_number": "C32",
            "symbol": "XTZUSDT", "asset_class": "crypto", "side": "BUY",
            "account": "Bybit Demo", "currency": "USDT",
            "open_time": "2021-05-06T03:00:00Z", "close_time": "2021-05-06T04:00:00Z",
            "entry_price": 10.0, "exit_price": 10.1, "stop_loss": 9.8,
            "take_profit": 10.1, "result_pct": 1.0, "r_multiple": 0.8,
            "net_profit": 1.0, "commission": 0.08, "trade_duration_seconds": 120,
        },
    ]
    snapshot["stats"] = {
        "totals": {},
        "groups": {
            "by_market": {"overall": {}, "fx": {}, "crypto": {}},
            "risk_expectancy": {}, "duration": {}, "leaders": {},
        },
        "by_instrument": [],
    }
    return snapshot


def _job8_make_trade_folders(snapshot, forex_root: Path, crypto_root: Path):
    import calendar

    for row in snapshot["items"]:
        root = forex_root if row["asset_class"] == "fx" else crypto_root
        opened = datetime.fromisoformat(row["open_time"].replace("Z", "+00:00"))
        folder = root / str(opened.year) / calendar.month_name[opened.month].upper() / (
            f"{row['trade_number']} {row['symbol']} Trade Folder"
        )
        folder.mkdir(parents=True, exist_ok=True)


def test_stats1_trade_source_links_resolve_exact_existing_folders(tmp_path: Path, monkeypatch):
    from tools import master_journal_workbook as journal

    snapshot = _job8_stats1_link_snapshot()
    forex_root = tmp_path / "FOREX chart root"
    crypto_root = tmp_path / "CRYPTO chart root"
    _job8_make_trade_folders(snapshot, forex_root, crypto_root)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex_root))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(crypto_root))
    journal._TRADE_FOLDER_INDEX_CACHE.clear()

    output = tmp_path / "stats1-source-links.xlsx"
    result = build_master_journal_workbook(
        snapshot, output, publish_recommendation_assets=False
    )
    assert result["ok"] is True
    assert result["diagnostics"]["stats1_trade_source_hyperlinks_added"] > 0

    wb = load_workbook(output)
    try:
        ws = wb[STATS1_SHEET]
        source_cells = [
            cell for cell in ws._cells.values()
            if isinstance(cell.value, str)
            and journal._STATS1_TRADE_REFERENCE_SUFFIX_RE.search(cell.value)
        ]
        assert source_cells
        assert all(cell.hyperlink is not None for cell in source_cells)

        crypto_a = (crypto_root / "2021" / "MAY" / "C31 XTZUSDT Trade Folder").resolve().as_uri()
        crypto_b = (crypto_root / "2021" / "MAY" / "C32 XTZUSDT Trade Folder").resolve().as_uri()
        fx_target = (forex_root / "2021" / "MAY" / "F12 EURUSD Trade Folder").resolve().as_uri()
        assert "%20" in crypto_a and "%20" in fx_target
        assert any(
            cell.value == "2.00% - XTZUSDT 2021-05-06"
            and cell.hyperlink.target == crypto_a
            for cell in source_cells
        )
        assert any(
            cell.value == "1.00% - XTZUSDT 2021-05-06"
            and cell.hyperlink.target == crypto_b
            for cell in source_cells
        )
        assert any(
            cell.value == "1.00% - EURUSD 2021-05-06"
            and cell.hyperlink.target == fx_target
            for cell in source_cells
        )

        def metric_cell(label, market_col):
            row = next(
                row for row in range(1, ws.max_row + 1)
                if str(ws.cell(row, 1).value or "").strip() == label
            )
            return ws.cell(row, market_col)

        assert metric_cell("Min Commission", 4).hyperlink.target == crypto_a
        assert metric_cell("Max Commission", 4).hyperlink.target == crypto_b
        for label in ("Min Commission", "Max Commission"):
            overall_commission = metric_cell(label, 2)
            assert overall_commission.value in (None, "")
            assert overall_commission.hyperlink is None

        label_link = "file:///manual-label-reference"
        recommendation_link = "file:///existing-recommendation-chart.html"
        ws["A2"].hyperlink = label_link
        recommendation_row = next(
            row for row in range(2, ws.max_row + 1)
            if str(ws.cell(row, 1).value or "").strip().casefold() == "recommendation"
        )
        ws.cell(recommendation_row, 2).hyperlink = recommendation_link
        target_cell = next(
            cell for cell in source_cells
            if cell.value == "2.00% - XTZUSDT 2021-05-06"
        )
        row_by_id = {row["id"]: row for row in snapshot["items"]}
        before = (target_cell.value, target_cell.number_format, copy(target_cell._style))
        journal._apply_stats1_trade_source_hyperlinks(
            ws,
            {(target_cell.row, target_cell.column): journal._trade_metric_ref(row_by_id["xtz-trade-a"], "max_result_pct", 2.0)},
            snapshot["items"],
            wb["Trade Log"],
            {},
            stale_coordinates=journal._stats1_existing_trade_reference_cells(ws),
            forex_root=forex_root,
            crypto_root=crypto_root,
        )
        assert ws["A2"].hyperlink.target == label_link
        assert ws.cell(recommendation_row, 2).hyperlink.target == recommendation_link
        assert (target_cell.value, target_cell.number_format, target_cell._style) == before
        assert target_cell.hyperlink.target == crypto_a
    finally:
        wb.close()
        journal._TRADE_FOLDER_INDEX_CACHE.clear()


def test_stats1_trade_source_links_do_not_guess_or_keep_stale_targets(tmp_path: Path):
    from openpyxl import Workbook
    from tools import master_journal_workbook as journal

    crypto_root = tmp_path / "legacy CRYPTO root"
    forex_root = tmp_path / "legacy FOREX root"
    legacy_file = crypto_root / "2021" / "MAY" / "screenshots" / "C99 XTZUSDT.png"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_bytes(b"fixture")
    old_folder = crypto_root / "2021" / "MAY" / "C40 XTZUSDT Old Folder"
    new_folder = crypto_root / "2021" / "MAY" / "C42 XTZUSDT New Folder"
    fx_folder = forex_root / "2021" / "MAY" / "F12 EURUSD Trade Folder"
    old_folder.mkdir(parents=True)
    new_folder.mkdir(parents=True)
    fx_folder.mkdir(parents=True)

    rows = [
        {"id": "amb-a", "row_type": "trade", "trade_number": "C41", "symbol": "XTZUSDT", "asset_class": "crypto", "account": "Bybit Demo", "open_time": "2021-05-06T01:00:00Z", "close_time": "2021-05-06T02:00:00Z", "result_pct": 0.75, "trade_duration_seconds": 3600},
        {"id": "amb-b", "row_type": "trade", "trade_number": "C43", "symbol": "XTZUSDT", "asset_class": "crypto", "account": "Bybit Demo", "open_time": "2021-05-06T03:00:00Z", "close_time": "2021-05-06T04:00:00Z", "result_pct": 0.75, "trade_duration_seconds": 3600},
        {"id": "legacy-file", "row_type": "trade", "trade_number": "C99", "symbol": "XTZUSDT", "asset_class": "crypto", "account": "Bybit Demo", "open_time": "2021-05-06T01:00:00Z", "close_time": "2021-05-06T02:00:00Z", "result_pct": 0.75, "trade_duration_seconds": 3600},
        {"id": "changed", "row_type": "trade", "trade_number": "C42", "symbol": "XTZUSDT", "asset_class": "crypto", "account": "Bybit Demo", "open_time": "2021-05-06T05:00:00Z", "close_time": "2021-05-06T06:00:00Z", "result_pct": 0.5, "trade_duration_seconds": 3600},
        {"id": "working-fx", "row_type": "trade", "trade_number": "F12", "symbol": "EURUSD", "asset_class": "fx", "account": "Pepperstone Demo", "open_time": "2021-05-06T01:00:00Z", "close_time": "2021-05-06T02:00:00Z", "result_pct": 0.9, "trade_duration_seconds": 3600},
    ]
    wb = Workbook()
    ws = wb.active
    ws.title = STATS1_SHEET
    for col, label in enumerate(("Overall", "FX", "Crypto"), start=2):
        ws.cell(1, col).value = label
    ws["B2"] = "0.75% - XTZUSDT 2021-05-06"
    ws["B3"] = "0.75% - XTZUSDT 2021-05-06"
    ws["B4"] = "0.75% - XTZUSDT 2021-05-06"
    ws["B5"] = "0.50% - XTZUSDT 2021-05-06"
    ws["B5"].hyperlink = old_folder.resolve().as_uri()
    ws["C6"] = "0.90% - EURUSD 2021-05-06"
    ws["D6"] = "0.50% - XTZUSDT 2021-05-06"
    ws["A2"] = "Manual reference"
    ws["A2"].hyperlink = "file:///manual-reference"
    ws["A7"] = "Recommendation"
    ws["B7"] = "SL 0.75%"
    ws["B7"].hyperlink = "file:///recommendation-chart"
    ws["B7"].font = Font(name="Calibri", size=11, color="0563C1", underline="single")
    for coordinate, font in (
        ("B2", Font(name="Calibri", size=10, color="222222")),
        ("B3", Font(name="Calibri", size=10, italic=True, color="333333")),
        ("B4", Font(name="Calibri", size=10, bold=True, color="444444")),
    ):
        ws[coordinate].font = font
    ws["B5"].font = Font(
        name="Arial", size=13, bold=True, italic=True, underline="double",
        strike=True, color="222222",
    )
    ws["B5"].fill = PatternFill(fill_type="solid", fgColor="E2F0D9")
    ws["B5"].border = Border(bottom=Side(style="thin", color="224466"))
    ws["B5"].alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)
    ws["C6"].font = Font(
        name="Calibri", size=10, italic=True, underline=None,
        strike=True, color="333333",
    )
    ws["C6"].fill = PatternFill(fill_type="solid", fgColor="DDEEFF")
    ws["C6"].alignment = Alignment(horizontal="right", vertical="center", indent=1)
    ws["D6"].font = Font(name="Times New Roman", size=12, bold=True, color="555555")
    ws["D6"].border = Border(left=Side(style="dashed", color="884422"))
    ws["D6"].alignment = Alignment(horizontal="center", vertical="bottom", shrink_to_fit=True)
    ws["A2"].font = Font(name="Arial", size=9, italic=True, color="7030A0")
    ws["A2"].alignment = Alignment(horizontal="right", vertical="top")
    original_text = ws["B5"].value
    original_fonts = {coordinate: copy(ws[coordinate].font) for coordinate in ("B5", "C6", "D6")}
    original_styles = {coordinate: copy(ws[coordinate]._style) for coordinate in ("B5", "C6", "D6")}
    unresolved_presentation = {
        coordinate: (ws[coordinate].value, copy(ws[coordinate]._style), copy(ws[coordinate].font))
        for coordinate in ("B2", "B3", "B4")
    }
    manual_presentation = {
        coordinate: (ws[coordinate].value, copy(ws[coordinate]._style), copy(ws[coordinate].font), ws[coordinate].hyperlink.target)
        for coordinate in ("A2", "B7")
    }
    working_texts = {coordinate: ws[coordinate].value for coordinate in ("B5", "C6", "D6")}

    sources = {
        (2, 2): {"id": "not-present", "symbol": "XTZUSDT", "metric_key": "max_result_pct", "metric_value": 0.75},
        (3, 2): {"symbol": "XTZUSDT", "account": "Bybit Demo", "date": "2021-05-06", "metric_key": "max_result_pct", "metric_value": 0.75},
        (4, 2): journal._trade_metric_ref(rows[2], "max_result_pct", 0.75),
        (5, 2): journal._trade_metric_ref(rows[3], "max_result_pct", 0.5),
        (6, 3): journal._trade_metric_ref(rows[4], "max_result_pct", 0.9),
        (6, 4): journal._trade_metric_ref(rows[3], "max_result_pct", 0.5),
    }
    diagnostics = {}
    journal._TRADE_FOLDER_INDEX_CACHE.clear()
    try:
        result = journal._apply_stats1_trade_source_hyperlinks(
            ws,
            sources,
            rows,
            diagnostics=diagnostics,
            stale_coordinates=journal._stats1_existing_trade_reference_cells(ws),
            crypto_root=crypto_root,
            forex_root=forex_root,
        )
        assert result["linked"] == 3
        assert ws["B2"].hyperlink is None
        assert ws["B3"].hyperlink is None
        assert ws["B4"].hyperlink is None
        assert ws["B5"].hyperlink.target == new_folder.resolve().as_uri()
        assert ws["B5"].value == original_text
        assert ws["C6"].hyperlink.target == fx_folder.resolve().as_uri()
        assert ws["D6"].hyperlink.target == new_folder.resolve().as_uri()

        def assert_only_font_colour_changed(coordinate):
            cell = ws[coordinate]
            expected_font = copy(original_fonts[coordinate])
            expected_font.color = "0563C1"
            assert cell.font == expected_font
            assert cell.font.color.type == "rgb"
            assert cell.font.color.rgb.upper().endswith("0563C1")
            expected_style = copy(original_styles[coordinate])
            expected_style.fontId = cell._style.fontId
            assert cell._style == expected_style
            assert cell.value == working_texts[coordinate]

        for coordinate in ("B5", "C6", "D6"):
            assert_only_font_colour_changed(coordinate)
            assert ws[coordinate].font.name == original_fonts[coordinate].name
            assert ws[coordinate].font.sz == original_fonts[coordinate].sz
            assert ws[coordinate].font.bold == original_fonts[coordinate].bold
            assert ws[coordinate].font.italic == original_fonts[coordinate].italic
            assert ws[coordinate].font.underline == original_fonts[coordinate].underline
            assert ws[coordinate].font.strike == original_fonts[coordinate].strike

        for coordinate, (value, style, font) in unresolved_presentation.items():
            assert ws[coordinate].hyperlink is None
            assert (ws[coordinate].value, ws[coordinate]._style, ws[coordinate].font) == (value, style, font)
        for coordinate, (value, style, font, target) in manual_presentation.items():
            assert (ws[coordinate].value, ws[coordinate]._style, ws[coordinate].font) == (value, style, font)
            assert ws[coordinate].hyperlink.target == target
        reasons = {item["cell"]: item["reason"] for item in result["unresolved"]}
        assert reasons == {
            "B2": "missing_source_trade",
            "B3": "ambiguous_source_identity",
            "B4": "resolved_target_is_not_trade_folder",
        }
        assert diagnostics["stats1_trade_source_hyperlinks_unresolved"] == result["unresolved"]

        # Simulate preservation restoring its saved original font before the shared link helper runs.
        for coordinate, font in original_fonts.items():
            ws[coordinate].font = copy(font)
            assert ws[coordinate].font.color.rgb.upper().endswith(font.color.rgb[-6:].upper())
        result_again = journal._apply_stats1_trade_source_hyperlinks(
            ws,
            sources,
            rows,
            diagnostics={},
            stale_coordinates=journal._stats1_existing_trade_reference_cells(ws),
            crypto_root=crypto_root,
            forex_root=forex_root,
        )
        assert result_again["linked"] == 3
        for coordinate in ("B5", "C6", "D6"):
            assert_only_font_colour_changed(coordinate)
        after_reapply = {
            coordinate: (ws[coordinate].value, copy(ws[coordinate]._style), copy(ws[coordinate].font), ws[coordinate].hyperlink.target)
            for coordinate in ("B5", "C6", "D6")
        }
        journal._apply_stats1_trade_source_hyperlinks(
            ws,
            sources,
            rows,
            diagnostics={},
            stale_coordinates=journal._stats1_existing_trade_reference_cells(ws),
            crypto_root=crypto_root,
            forex_root=forex_root,
        )
        assert {
            coordinate: (ws[coordinate].value, copy(ws[coordinate]._style), copy(ws[coordinate].font), ws[coordinate].hyperlink.target)
            for coordinate in ("B5", "C6", "D6")
        } == after_reapply

        # Keep a formula sentinel and freeze resolved presentation properties
        # before serialization. StyleArray indices are workbook-local and may
        # be renumbered by save/reopen even when the actual properties match.
        ws["E8"] = "=1+1"

        def resolved_presentation(cell):
            hyperlink = cell.hyperlink
            hyperlink_properties = None if hyperlink is None else (
                hyperlink.target,
                hyperlink.location,
                hyperlink.tooltip,
                hyperlink.display,
                hyperlink.ref,
            )
            return {
                "value": cell.value,
                "data_type": cell.data_type,
                "number_format": cell.number_format,
                "font": copy(cell.font),
                "alignment": copy(cell.alignment),
                "fill": copy(cell.fill),
                "border": copy(cell.border),
                "protection": copy(cell.protection),
                "hyperlink": hyperlink_properties,
            }

        roundtrip_coordinates = (
            "A2", "B2", "B3", "B4", "B5", "C6", "D6", "B7", "E8",
        )
        roundtrip_presentation = {
            coordinate: resolved_presentation(ws[coordinate])
            for coordinate in roundtrip_coordinates
        }
        sheet_order_before = tuple(wb.sheetnames)
        layout_before = {
            sheet.title: {
                "dimensions": (sheet.max_row, sheet.max_column, sheet.calculate_dimension()),
                "merged_ranges": tuple(sorted(str(rng) for rng in sheet.merged_cells.ranges)),
                "row_dimensions": tuple(sorted(
                    (index, dim.height, dim.hidden, dim.outlineLevel, dim.collapsed)
                    for index, dim in sheet.row_dimensions.items()
                )),
                "column_dimensions": tuple(sorted(
                    (key, dim.min, dim.max, dim.width, dim.hidden, dim.outlineLevel, dim.collapsed)
                    for key, dim in sheet.column_dimensions.items()
                )),
            }
            for sheet in wb.worksheets
        }
        workbook_path = tmp_path / "stats1-blue-trade-links.xlsx"
        wb.save(workbook_path)
        saved = load_workbook(workbook_path, data_only=False)
        try:
            saved_ws = saved[STATS1_SHEET]
            assert tuple(saved.sheetnames) == sheet_order_before
            layout_after = {
                sheet.title: {
                    "dimensions": (sheet.max_row, sheet.max_column, sheet.calculate_dimension()),
                    "merged_ranges": tuple(sorted(str(rng) for rng in sheet.merged_cells.ranges)),
                    "row_dimensions": tuple(sorted(
                        (index, dim.height, dim.hidden, dim.outlineLevel, dim.collapsed)
                        for index, dim in sheet.row_dimensions.items()
                    )),
                    "column_dimensions": tuple(sorted(
                        (key, dim.min, dim.max, dim.width, dim.hidden, dim.outlineLevel, dim.collapsed)
                        for key, dim in sheet.column_dimensions.items()
                    )),
                }
                for sheet in saved.worksheets
            }
            assert layout_after == layout_before
            assert saved_ws["E8"].value == "=1+1"
            assert saved_ws["E8"].data_type == "f"
            for coordinate, target in (
                ("B5", new_folder.resolve().as_uri()),
                ("C6", fx_folder.resolve().as_uri()),
                ("D6", new_folder.resolve().as_uri()),
            ):
                assert saved_ws[coordinate].hyperlink.target == target
                assert saved_ws[coordinate].value == working_texts[coordinate]
                expected_font = copy(original_fonts[coordinate])
                expected_font.color = "0563C1"
                assert saved_ws[coordinate].font == expected_font
            for coordinate, expected in roundtrip_presentation.items():
                assert resolved_presentation(saved_ws[coordinate]) == expected
            assert saved_ws["B2"].hyperlink is None
            assert saved_ws["B3"].hyperlink is None
            assert saved_ws["B4"].hyperlink is None
        finally:
            saved.close()

        stale = journal._stats1_existing_trade_reference_cells(ws)
        journal._apply_stats1_trade_source_hyperlinks(
            ws, {}, rows, diagnostics={}, stale_coordinates=stale,
            crypto_root=crypto_root, forex_root=forex_root,
        )
        assert ws["B5"].hyperlink is None
        assert ws["B5"].value == original_text
        assert ws["C6"].hyperlink is None
        assert ws["D6"].hyperlink is None
    finally:
        wb.close()
        journal._TRADE_FOLDER_INDEX_CACHE.clear()


def test_stats1_trade_source_links_survive_preservation_refresh_without_layout_changes(
    tmp_path: Path, monkeypatch, request
):
    import faulthandler
    import os
    import time

    from openpyxl.styles import Font
    from tools import master_journal_workbook as journal

    case_started = time.monotonic()

    def timing_start(stage):
        started = time.monotonic()
        print(f"[job8-stage] {stage} START +{started - case_started:.2f}s", flush=True)
        return started

    def timing_end(stage, started):
        ended = time.monotonic()
        print(
            f"[job8-stage] {stage} END +{ended - case_started:.2f}s "
            f"duration={ended - started:.2f}s",
            flush=True,
        )

    stack_dump_path = Path(
        os.environ.get("JOB8_STACK_DUMP_PATH", tmp_path / "job8_stackdump.txt")
    )
    stack_dump_path.parent.mkdir(parents=True, exist_ok=True)
    stack_dump_file = stack_dump_path.open("w", encoding="utf-8", buffering=1)

    def cancel_stack_dump():
        faulthandler.cancel_dump_traceback_later()
        stack_dump_file.close()

    request.addfinalizer(cancel_stack_dump)
    faulthandler.dump_traceback_later(300, repeat=False, file=stack_dump_file)
    fixture_started = timing_start("fixture generation")
    snapshot = _job8_stats1_link_snapshot()
    snapshot["items"][0].update(result_pct=-1.0, r_multiple=-0.8, net_profit=-1.0)
    forex_root = tmp_path / "FOREX chart root"
    crypto_root = tmp_path / "CRYPTO chart root"
    _job8_make_trade_folders(snapshot, forex_root, crypto_root)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex_root))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(crypto_root))
    journal._TRADE_FOLDER_INDEX_CACHE.clear()
    path = tmp_path / "preserved-stats1-source-links.xlsx"
    built = build_master_journal_workbook(
        snapshot, path, publish_recommendation_assets=False
    )
    assert built["ok"] is True
    timing_end("fixture generation", fixture_started)
    print("[job8-stage] baseline preparation NOT USED", flush=True)

    def saved_stats1_hyperlinks(workbook_path):
        ns = {
            "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
            "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "pkg": "http://schemas.openxmlformats.org/package/2006/relationships",
        }
        with zipfile.ZipFile(workbook_path) as package:
            sheet = ET.fromstring(package.read("xl/worksheets/sheet1.xml"))
            relationships = ET.fromstring(
                package.read("xl/worksheets/_rels/sheet1.xml.rels")
            )
        targets = {
            item.attrib["Id"]: item.attrib.get("Target", "")
            for item in relationships.findall("pkg:Relationship", ns)
            if item.attrib.get("Type", "").endswith("/hyperlink")
        }
        refs = [
            (item.attrib.get("ref", ""), targets.get(item.attrib.get(f"{{{ns['rel']}}}id", ""), ""))
            for item in sheet.findall("main:hyperlinks/main:hyperlink", ns)
        ]
        assert len([ref for ref, _target in refs]) == len(set(ref for ref, _target in refs))
        return tuple(sorted(refs))

    authored_workbook_started = timing_start("authored workbook reload/setup")
    wb = load_workbook(path)
    try:
        stats1 = wb[STATS1_SHEET]
        stats1["A2"].hyperlink = "file:///manual-label-reference"
        stats1["A2"].font = Font(name="Calibri", size=11, bold=True, italic=True)
        stats1["J1"] = "=1+2"
        recommendation_row = next(
            row for row in range(2, stats1.max_row + 1)
            if str(stats1.cell(row, 1).value or "").strip().casefold() == "recommendation"
            and row > 2
        )
        recommendation_cell = stats1.cell(recommendation_row, 2)
        recommendation_target = recommendation_cell.hyperlink.target if recommendation_cell.hyperlink else None
        assert recommendation_target
        wb.save(path)
    finally:
        wb.close()
    initial_hyperlinks = saved_stats1_hyperlinks(path)
    timing_end("authored workbook reload/setup", authored_workbook_started)

    row_id_to_link = {}
    baseline_capture_started = timing_start("initial workbook reload/capture")
    initial = load_workbook(path, data_only=False)
    try:
        stats1 = initial[STATS1_SHEET]
        trade_log = initial["Trade Log"]
        headers = journal._trade_log_header_map(trade_log)
        source_id_col = headers["Row ID"]
        number_col = headers[TRADE_NUMBER_HEADER]
        row_id_to_link = {
            str(trade_log.cell(row, source_id_col).value): str(trade_log.cell(row, number_col).value)
            for row in range(TRADE_LOG_DATA_START_ROW, trade_log.max_row + 1)
            if trade_log.cell(row, source_id_col).value
        }
        assert row_id_to_link["xtz-trade-a"] == "C31"
        assert stats1["A2"].hyperlink.target == "file:///manual-label-reference"
        assert stats1["A2"].font.italic is True
        assert stats1["J1"].value == "=1+2"
        max_win_row = next(
            row for row in range(1, stats1.max_row + 1)
            if str(stats1.cell(row, 1).value or "").strip() == "Max win %"
        )
        source_cell = stats1.cell(max_win_row, 2)
        source_coordinate = source_cell.coordinate
        expected_target = (crypto_root / "2021" / "MAY" / "C31 XTZUSDT Trade Folder").resolve().as_uri()
        assert source_cell.hyperlink.target == expected_target
        source_style = copy(source_cell._style)
        source_number_format = source_cell.number_format
        wrong_outcome_source_cells = (
            "C42", "C44", "C45", "C47", "C48", "C50", "C53", "C56",
            "D59", "D61", "D62", "D64", "D65", "D67",
        )
        assert all(
            stats1[coordinate].value in (None, "")
            and stats1[coordinate].hyperlink is None
            for coordinate in wrong_outcome_source_cells
        )
        for label in ("Min Commission", "Max Commission"):
            row = next(
                row for row in range(1, stats1.max_row + 1)
                if str(stats1.cell(row, 1).value or "").strip() == label
            )
            assert stats1.cell(row, 2).value in (None, "")
            assert stats1.cell(row, 2).hyperlink is None
        balance = initial[STATS2_SHEET]["B3"].value
        balance_format = initial[STATS2_SHEET]["B3"].number_format
        sheet_order = list(initial.sheetnames)
        recommendation_link_before = recommendation_target
    finally:
        initial.close()
    timing_end("initial workbook reload/capture", baseline_capture_started)

    results = []
    for refresh_index in range(2):
        refresh_label = f"preservation refresh {refresh_index + 1}"
        refresh_started = timing_start(refresh_label)
        refreshed = update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        timing_end(refresh_label, refresh_started)
        assert refreshed["ok"] is True, refreshed
        candidate = Path(refreshed["candidate_path"])
        candidate_capture_label = f"candidate reload/capture {refresh_index + 1}"
        candidate_capture_started = timing_start(candidate_capture_label)
        candidate_wb = load_workbook(candidate, data_only=False)
        try:
            stats1 = candidate_wb[STATS1_SHEET]
            trade_log = candidate_wb["Trade Log"]
            cell = stats1[source_coordinate]
            assert cell.value == "2.00% - XTZUSDT 2021-05-06"
            assert cell.hyperlink.target == expected_target
            assert cell._style == source_style
            assert cell.number_format == source_number_format
            assert all(
                stats1[coordinate].value in (None, "")
                and stats1[coordinate].hyperlink is None
                for coordinate in wrong_outcome_source_cells
            )
            for label in ("Min Commission", "Max Commission"):
                row = next(
                    row for row in range(1, stats1.max_row + 1)
                    if str(stats1.cell(row, 1).value or "").strip() == label
                )
                assert stats1.cell(row, 2).value in (None, "")
                assert stats1.cell(row, 2).hyperlink is None
            assert stats1["A2"].hyperlink.target == "file:///manual-label-reference"
            assert stats1["A2"].font.italic is True
            assert stats1["J1"].value == "=1+2"
            assert candidate_wb[STATS2_SHEET]["B3"].value == balance
            assert candidate_wb[STATS2_SHEET]["B3"].number_format == balance_format
            assert list(candidate_wb.sheetnames) == sheet_order
            refreshed_recommendation_row = next(
                row for row in range(2, stats1.max_row + 1)
                if str(stats1.cell(row, 1).value or "").strip().casefold() == "recommendation"
                and row > 2
            )
            refreshed_recommendation = stats1.cell(refreshed_recommendation_row, 2).hyperlink
            assert refreshed_recommendation is not None
            assert refreshed_recommendation.target == recommendation_link_before
            assert saved_stats1_hyperlinks(candidate) == initial_hyperlinks
            refreshed_source_cell = stats1[source_coordinate]
            assert refreshed_source_cell.value == "2.00% - XTZUSDT 2021-05-06"
            assert refreshed_source_cell.hyperlink.target == expected_target
            results.append((refreshed_source_cell.value, refreshed_source_cell.hyperlink.target))
        finally:
            candidate_wb.close()
            timing_end(candidate_capture_label, candidate_capture_started)
        candidate.replace(path)

    final_assertions_started = timing_start("final repeat-refresh assertions")
    assert results[0] == results[1]
    journal._TRADE_FOLDER_INDEX_CACHE.clear()
    timing_end("final repeat-refresh assertions", final_assertions_started)


def test_resync_preservation_accepts_owned_stats1_link_colour_and_rejects_authored_changes(
    tmp_path: Path,
    monkeypatch,
):
    from tools import master_journal_workbook as journal

    monkeypatch.setattr(journal, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal, "REPORT_MIN_END_YEAR", 2026)
    snapshot = _job8_stats1_link_snapshot()
    snapshot["items"][0].update(
        result_pct=-1.0,
        r_multiple=-0.8,
        net_profit=-1.0,
    )
    for index, row in enumerate(snapshot["items"], 1):
        row["open_time"] = f"2026-05-0{index}T01:00:00Z"
        row["close_time"] = f"2026-05-0{index}T02:00:00Z"
    forex_root = tmp_path / "FOREX exact folders"
    crypto_root = tmp_path / "CRYPTO exact folders"
    _job8_make_trade_folders(snapshot, forex_root, crypto_root)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex_root))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(crypto_root))
    journal._TRADE_FOLDER_INDEX_CACHE.clear()

    path = tmp_path / "stats1-link-colour-preservation.xlsx"
    built = build_master_journal_workbook(
        snapshot,
        path,
        publish_recommendation_assets=False,
    )
    assert built["ok"] is True

    wb = load_workbook(path, data_only=False)
    try:
        stats1 = wb[STATS1_SHEET]
        source_cells = sorted(
            (
                cell
                for cell in stats1._cells.values()
                if isinstance(cell.value, str)
                and journal._STATS1_TRADE_REFERENCE_SUFFIX_RE.search(cell.value)
                and cell.hyperlink is not None
            ),
            key=lambda cell: (cell.row, cell.column),
        )
        assert len(source_cells) >= 2
        existing_link = source_cells[0]
        newly_eligible = source_cells[1]
        existing_coordinate = existing_link.coordinate
        existing_target = existing_link.hyperlink.target
        assert existing_link.font.color.rgb.upper().endswith("0563C1")
        existing_presentation = {
            "value": existing_link.value,
            "font": copy(existing_link.font),
            "fill": copy(existing_link.fill),
            "border": copy(existing_link.border),
            "alignment": copy(existing_link.alignment),
            "number_format": existing_link.number_format,
            "protection": copy(existing_link.protection),
        }

        newly_coordinate = newly_eligible.coordinate
        newly_target = newly_eligible.hyperlink.target
        authored_font = copy(newly_eligible.font)
        authored_font.bold = True
        authored_font.italic = True
        authored_font.color = "123456"
        newly_eligible.font = authored_font
        newly_eligible.number_format = '0.0000" authored"'
        newly_eligible.hyperlink = None
        expected_link_font = copy(authored_font)
        expected_link_font.color = "0563C1"

        stats1["A2"].hyperlink = "file:///manual-stats1-link"
        stats1["A2"].comment = Comment("manual note", "Alex")
        stats1["J1"] = "=1+2"
        stats1["J2"].fill = PatternFill("solid", fgColor="ABCDEF")
        stats1["J2"].border = Border(
            left=Side(style="thin", color="123456")
        )
        stats1["J2"].alignment = Alignment(horizontal="center")
        stats1.freeze_panes = stats1.freeze_panes
        recommendation_cells = [
            stats1.cell(row, col)
            for row in range(2, stats1.max_row + 1)
            for col in range(2, min(4, stats1.max_column) + 1)
            if str(stats1.cell(row, 1).value or "").strip().casefold()
            == "recommendation"
            and stats1.cell(row, col).hyperlink is not None
        ]
        assert recommendation_cells
        recommendation_coordinate = recommendation_cells[0].coordinate
        recommendation_target = recommendation_cells[0].hyperlink.target
        sheet_order = tuple(wb.sheetnames)
        stats1_dimensions = (
            stats1.max_row,
            stats1.max_column,
            stats1.calculate_dimension(),
            tuple(sorted(str(item) for item in stats1.merged_cells.ranges)),
        )
        balance_value = wb[STATS2_SHEET]["B3"].value
        balance_format = wb[STATS2_SHEET]["B3"].number_format
        wb.save(path)
    finally:
        wb.close()

    initial_wb = load_workbook(path, data_only=False)
    try:
        initial_contract = journal._workbook_preservation_contract(initial_wb)
    finally:
        initial_wb.close()

    candidate_contracts = []
    for refresh_index in range(2):
        result = update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True, result
        assert result["diagnostics"]["preservation_contract_verified"] is True
        candidate = Path(result["candidate_path"])
        assert candidate.is_file()
        candidate_wb = load_workbook(candidate, data_only=False)
        try:
            stats1 = candidate_wb[STATS1_SHEET]
            existing = stats1[existing_coordinate]
            newly = stats1[newly_coordinate]
            assert existing.value == existing_presentation["value"]
            assert existing.hyperlink.target == existing_target
            assert existing.font == existing_presentation["font"]
            assert existing.fill == existing_presentation["fill"]
            assert existing.border == existing_presentation["border"]
            assert existing.alignment == existing_presentation["alignment"]
            assert existing.number_format == existing_presentation["number_format"]
            assert existing.protection == existing_presentation["protection"]
            assert newly.hyperlink.target == newly_target
            assert newly.font == expected_link_font
            assert newly.number_format == '0.0000" authored"'
            assert stats1["A2"].hyperlink.target == "file:///manual-stats1-link"
            assert stats1["A2"].comment.text == "manual note"
            assert stats1["A2"].comment.author == "Alex"
            assert stats1["J1"].value == "=1+2"
            assert stats1["J1"].data_type == "f"
            assert stats1["J2"].fill.fgColor.rgb.upper().endswith("ABCDEF")
            assert stats1["J2"].border.left.style == "thin"
            assert stats1["J2"].alignment.horizontal == "center"
            assert stats1[recommendation_coordinate].hyperlink.target == (
                recommendation_target
            )
            assert tuple(candidate_wb.sheetnames) == sheet_order
            assert (
                stats1.max_row,
                stats1.max_column,
                stats1.calculate_dimension(),
                tuple(sorted(str(item) for item in stats1.merged_cells.ranges)),
            ) == stats1_dimensions
            assert candidate_wb[STATS2_SHEET]["B3"].value == balance_value
            assert (
                candidate_wb[STATS2_SHEET]["B3"].number_format
                == balance_format
            )
            candidate_contracts.append(
                journal._workbook_preservation_contract(candidate_wb)
            )
        finally:
            candidate_wb.close()
        candidate.replace(path)

    assert candidate_contracts[0] == candidate_contracts[1]
    assert initial_contract["stats1_presentation"][newly_coordinate]["font"] != (
        candidate_contracts[0]["stats1_presentation"][newly_coordinate]["font"]
    )
    assert all(
        initial_contract["stats1_presentation"][newly_coordinate][key]
        == candidate_contracts[0]["stats1_presentation"][newly_coordinate][key]
        for key in (
            "fill",
            "border",
            "alignment",
            "number_format",
            "protection",
            "comment",
            "style_flags",
        )
    )

    final_wb = load_workbook(path, data_only=False)
    try:
        stats1 = final_wb[STATS1_SHEET]
        protected_source = journal._workbook_preservation_contract(final_wb)

        original_label_font = copy(stats1["A2"].font)
        changed_label_font = copy(original_label_font)
        changed_label_font.bold = not bool(original_label_font.bold)
        stats1["A2"].font = changed_label_font
        protected_font_change = journal._workbook_preservation_contract(final_wb)
        with pytest.raises(
            RuntimeError,
            match=r"stats1_presentation.*A2.*font",
        ):
            journal._assert_workbook_preservation_contract(
                protected_source,
                protected_font_change,
            )
        stats1["A2"].font = original_label_font

        stats1["J2"].alignment = Alignment(horizontal="right")
        protected_alignment_change = journal._workbook_preservation_contract(
            final_wb
        )
        with pytest.raises(
            RuntimeError,
            match=r"stats1_presentation.*J2.*alignment",
        ):
            journal._assert_workbook_preservation_contract(
                protected_source,
                protected_alignment_change,
            )

        unresolved = stats1["K2"]
        unresolved.value = "9.99% - MISSING 2026-05-01"
        unresolved.font = Font(name="Calibri", size=11, color="654321")
        unresolved_font = copy(unresolved.font)
        unresolved_result = journal._apply_stats1_trade_source_hyperlinks(
            stats1,
            {(2, 11): {"id": "missing-source", "symbol": "MISSING"}},
            snapshot["items"],
            final_wb["Trade Log"],
            diagnostics={},
            forex_root=forex_root,
            crypto_root=crypto_root,
        )
        assert unresolved_result["linked"] == 0
        assert unresolved_result["unresolved"][0]["reason"] == (
            "missing_source_trade"
        )
        assert unresolved.hyperlink is None
        assert unresolved.font == unresolved_font
    finally:
        final_wb.close()
        journal._TRADE_FOLDER_INDEX_CACHE.clear()


def test_trade_log_left_alignment_restores_data_and_preserves_stats1_links():
    wb = Workbook()
    trade_log = wb.active
    trade_log.title = "Trade Log"
    stats1 = wb.create_sheet(STATS1_SHEET)
    presentation = wb.create_sheet("P&L Calendar")

    header_templates = {
        mjw.TRADE_LOG_HEADERS[0]: mjw._snapshot_cell(trade_log["A1"])
    }
    mjw._write_trade_log_three_row_headers(trade_log, header_templates)

    cells = {
        "A4": "F001",
        "B4": "BTCUSDT",
        "C4": "trade-row-1",
        "D4": "=1+1",
        "F4": "manual trade note",
    }
    for coordinate, value in cells.items():
        trade_log[coordinate] = value
    trade_log["A4"].hyperlink = "file:///existing-trade-folder"
    trade_log["A4"].number_format = "@"
    trade_log["B4"].number_format = "@"
    trade_log["D4"].number_format = "0.00"
    trade_log["E4"].number_format = "0.000"
    trade_log.merge_cells("F4:G4")

    thin = Side(style="thin", color="224466")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for coordinate, horizontal, extras in (
        ("A4", "center", {"vertical": "center", "wrap_text": True, "indent": 1}),
        ("B4", "right", {"vertical": "top", "text_rotation": 15}),
        ("C4", "center", {"vertical": "center", "shrink_to_fit": True}),
        ("D4", "left", {"vertical": "bottom", "indent": 2}),
        ("E4", "center", {"vertical": "center", "wrap_text": True}),
        ("F4", "right", {"vertical": "center", "indent": 1}),
    ):
        cell = trade_log[coordinate]
        cell.alignment = Alignment(horizontal=horizontal, **extras)
        cell.font = Font(name="Calibri", size=11, bold=coordinate == "A2")
        cell.fill = PatternFill(fill_type="solid", fgColor="DDEEFF")
        cell.border = border
    trade_log["G4"].alignment = Alignment(horizontal="right", vertical="center", indent=2)

    stats1["A5"] = "Max win %"
    stats1["B5"] = "2.00% - BTCUSDT 2026-10-04"
    stats1["B5"].hyperlink = "file:///existing-trade-folder/F001"
    stats1["B5"].alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    stats1["B5"].font = Font(name="Arial", size=12, bold=True, color="000080")
    stats1["B5"].fill = PatternFill(fill_type="solid", fgColor="FFF2CC")
    stats1["B5"].border = border
    stats1["A2"] = "Manual reference"
    stats1["A2"].hyperlink = "file:///manual-reference"
    stats1["A2"].alignment = Alignment(horizontal="right", vertical="top", indent=1)
    stats1["A2"].font = Font(name="Calibri", size=10, italic=True)
    stats1["A2"].border = border
    presentation["C7"] = "October"
    presentation["C7"].alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
    presentation["C7"].fill = PatternFill(fill_type="solid", fgColor="E2F0D9")

    assert mjw._trade_log_has_three_row_headers(trade_log) is True
    assert mjw._trade_log_data_start_row(trade_log) == mjw.TRADE_LOG_DATA_START_ROW

    def hyperlink_signature(cell):
        link = cell.hyperlink
        if link is None:
            return None
        return (link.target, link.location, link.tooltip, link.display, link.ref)

    def signature(cell):
        return {
            "value": cell.value,
            "data_type": cell.data_type,
            "number_format": cell.number_format,
            "font": copy(cell.font),
            "fill": copy(cell.fill),
            "border": copy(cell.border),
            "protection": copy(cell.protection),
            "alignment": copy(cell.alignment),
            "hyperlink": hyperlink_signature(cell),
        }

    untouched_cells = [
        *(
            trade_log.cell(row, column)
            for row in range(1, mjw.TRADE_LOG_HEADER_ROWS + 1)
            for column in range(1, trade_log.max_column + 1)
        ),
        trade_log["E4"], trade_log["G4"],
        stats1["A2"], stats1["B5"], presentation["C7"],
    ]
    untouched_before = {cell.coordinate if cell.parent.title == "Trade Log" else f"{cell.parent.title}!{cell.coordinate}": signature(cell) for cell in untouched_cells}
    data_cells = [trade_log[coordinate] for coordinate in ("A4", "B4", "C4", "D4", "F4")]
    data_before = {cell.coordinate: signature(cell) for cell in data_cells}
    sheetnames_before = list(wb.sheetnames)
    merged_before = tuple(str(item) for item in trade_log.merged_cells.ranges)
    dimensions_before = {
        sheet.title: (
            sheet.max_row,
            sheet.max_column,
            tuple(sorted((key, value.height, value.hidden) for key, value in sheet.row_dimensions.items())),
            tuple(sorted((key, value.width, value.hidden) for key, value in sheet.column_dimensions.items())),
        )
        for sheet in wb.worksheets
    }

    mjw._apply_workbook_left_alignment(wb)

    for cell in data_cells:
        before = data_before[cell.coordinate]
        expected_alignment = copy(before["alignment"])
        expected_alignment.horizontal = "left"
        assert cell.alignment == expected_alignment
        assert cell.value == before["value"]
        assert cell.data_type == before["data_type"]
        assert cell.number_format == before["number_format"]
        assert cell.font == before["font"]
        assert cell.fill == before["fill"]
        assert cell.border == before["border"]
        assert cell.protection == before["protection"]
        assert hyperlink_signature(cell) == before["hyperlink"]

    for cell in untouched_cells:
        key = cell.coordinate if cell.parent.title == "Trade Log" else f"{cell.parent.title}!{cell.coordinate}"
        assert signature(cell) == untouched_before[key]
    assert list(wb.sheetnames) == sheetnames_before
    assert tuple(str(item) for item in trade_log.merged_cells.ranges) == merged_before
    assert {
        sheet.title: (
            sheet.max_row,
            sheet.max_column,
            tuple(sorted((key, value.height, value.hidden) for key, value in sheet.row_dimensions.items())),
            tuple(sorted((key, value.width, value.hidden) for key, value in sheet.column_dimensions.items())),
        )
        for sheet in wb.worksheets
    } == dimensions_before
    assert trade_log["A4"].hyperlink.target == "file:///existing-trade-folder"
    assert stats1["B5"].value == "2.00% - BTCUSDT 2026-10-04"
    assert stats1["B5"].hyperlink.target == "file:///existing-trade-folder/F001"
    assert stats1["A2"].hyperlink.target == "file:///manual-reference"

    after_first = {
        cell.coordinate if cell.parent.title == "Trade Log" else f"{cell.parent.title}!{cell.coordinate}": signature(cell)
        for cell in data_cells + untouched_cells
    }
    mjw._apply_workbook_left_alignment(wb)
    after_second = {
        cell.coordinate if cell.parent.title == "Trade Log" else f"{cell.parent.title}!{cell.coordinate}": signature(cell)
        for cell in data_cells + untouched_cells
    }
    assert after_second == after_first
    assert list(wb.sheetnames) == sheetnames_before
    assert tuple(str(item) for item in trade_log.merged_cells.ranges) == merged_before
    wb.close()


def test_pnl_calendar_monthly_net_r_preserves_existing_pct_and_count():
    rows = [
        {"id": "m1", "row_type": "trade", "close_time": "2026-05-01", "result_pct": 1.2, "r_multiple": 1.25},
        {"id": "m2", "row_type": "trade", "close_time": "2026-05-02", "result_pct": -0.2, "r_multiple": -0.25},
        {"id": "m3", "row_type": "trade", "close_time": "2026-05-03", "result_pct": 0.1},
        {"id": "j1", "row_type": "trade", "close_time": "2026-06-01", "result_pct": -0.8, "r_multiple": -0.00038475834753},
        {"id": "z1", "row_type": "trade", "close_time": "2027-01-01", "result_pct": 0.3, "r_multiple": 0.4},
        {"id": "z2", "row_type": "trade", "close_time": "2027-01-02", "result_pct": -0.3, "r_multiple": -0.4},
        {"id": "n1", "row_type": "trade", "close_time": "2027-02-01", "result_pct": 1.0, "r_multiple": float("nan")},
        {"id": "n2", "row_type": "trade", "close_time": "2027-02-02", "result_pct": -0.5, "r_multiple": float("inf")},
        {"id": "cash", "row_type": "cashflow", "close_time": "2026-05-04", "result_pct": 99, "r_multiple": 99},
        {"id": "test", "row_type": "trade", "close_time": "2026-05-05", "result_pct": 99, "r_multiple": 99, "is_test_trade": True},
        {"id": "bad_pct", "row_type": "trade", "close_time": "2026-05-06", "result_pct": None, "r_multiple": 99},
    ]
    for row in rows:
        row["open_time"] = row["close_time"]
    rows.extend([
        dict(id="year-cross", row_type="trade", open_time="2026-12-31T23:59:00-05:00",
             close_time="2027-01-01T22:00:00-05:00", result_pct=0.5, r_multiple=2.0),
        dict(id="missing-open", row_type="trade", close_time="2027-02-01", result_pct=99.0),
        dict(id="invalid-open", row_type="trade", open_time="not a date", close_time="2027-02-01", result_pct=99.0),
    ])
    before = deepcopy(rows)
    missing_open = set()
    monthly = mjw._pnl_calendar_monthly_values({"items": rows}, missing_open_time_ids=missing_open)

    assert missing_open == {"missing-open", "invalid-open"}
    assert monthly[(2026, 12)] == {"pct": 0.5, "count": 1, "net_r": 2.0, "r_count": 1}
    assert monthly[(2027, 1)]["count"] == 2
    assert monthly[(2026, 5)] == {"pct": pytest.approx(1.1), "count": 3, "net_r": pytest.approx(1.0), "r_count": 2}
    assert mjw._format_pnl_calendar_month_cell(**{
        "pct_points": monthly[(2026, 5)]["pct"],
        "count": monthly[(2026, 5)]["count"],
        "net_r": monthly[(2026, 5)]["net_r"],
        "r_count": monthly[(2026, 5)]["r_count"],
    }) == "1.10%, +1.00R, 3 trades"
    assert monthly[(2026, 6)]["net_r"] == pytest.approx(-0.00038475834753)
    assert mjw._format_pnl_calendar_month_cell(0.0, 2, 0.0, 2) == "0.00%, 0.00R, 2 trades"
    assert mjw._format_pnl_calendar_month_cell(0.0, 2, 0.0, 0) == "0.00%, R N/A, 2 trades"
    assert mjw._format_pnl_calendar_month_cell(0.0, 2, 0.4, 2) == "0.00%, +0.40R, 2 trades"
    assert mjw._format_pnl_calendar_month_cell(0.0, 2, 0.0, 2).find("0.00R") >= 0
    assert monthly[(2027, 1)]["net_r"] == 0.0
    assert monthly[(2027, 2)]["r_count"] == 0
    assert monthly[(2027, 2)]["count"] == 2
    assert rows == before


def test_pnl_calendar_net_r_column_widths_fit_complete_text():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "P&L Calendar"
    ws.column_dimensions["A"].width = 60
    ws.column_dimensions["B"].width = 90
    ws.column_dimensions["C"].width = 75
    ws["A2"].font = Font(name="Calibri", size=14, italic=True)
    ws.row_dimensions[6].height = 24
    snapshot = {"items": [
        {"id": "tiny", "row_type": "trade", "close_time": "2026-05-01", "result_pct": 1.2, "r_multiple": "0.000000000000000000000000384"},
        {"id": "partial", "row_type": "trade", "close_time": "2026-05-02", "result_pct": 0.4},
        {"id": "unavailable", "row_type": "trade", "close_time": "2026-06-01", "result_pct": -0.8, "r_multiple": float("inf")},
        {"id": "zero", "row_type": "trade", "close_time": "2027-01-01", "result_pct": 0.0, "r_multiple": 0.0},
    ]}

    mjw._write_pnl_calendar_one_line_layout(ws, snapshot)

    may = _calendar_month_cell(ws, 2026, "May")
    june = _calendar_month_cell(ws, 2026, "June")
    jan = _calendar_month_cell(ws, 2027, "January")
    tiny_r = "+" + mjw._format_decimal_presentation(
        "0.000000000000000000000000384", suffix="R"
    )
    assert may.value == f"1.60%, {tiny_r}, 2 trades"
    assert june.value == "-0.80%, R N/A, 1 trade"
    assert jan.value == "0.00%, 0.00R, 1 trade"
    assert _calendar_month_cell(ws, 2026, "April").value is None
    assert _cell_fill_rgb(may) == PROFIT_FILL
    assert _cell_fill_rgb(june) == LOSS_FILL
    assert _cell_fill_rgb(jan) == ""
    assert ws.column_dimensions["A"].width < 60
    assert ws.column_dimensions["B"].width < 90
    assert ws.column_dimensions["C"].width < 75
    for col in range(1, 4):
        dim = ws.column_dimensions[get_column_letter(col)]
        required = max(
            mjw._pnl_calendar_rendered_text_width(ws.cell(row, col).value, ws.cell(row, col).font)
            for row in range(1, 14)
        ) + 2.0
        assert dim.width >= required
    assert ws["A2"].font.name == "Calibri"
    assert ws["A2"].font.sz == 14
    assert ws["A2"].font.italic is True
    assert ws.row_dimensions[6].height == 24
    assert ws.freeze_panes == "B2"
    assert ws.auto_filter.ref == "A1:C13"
    wb.close()


def test_saved_calendar_reconciles_owned_summary_after_trade_append(tmp_path, monkeypatch):
    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)
    path = tmp_path / "Calendar.xlsx"
    snapshot = sample_snapshot()
    snapshot["items"] = [dict(snapshot["items"][0], id="may-existing",
                              close_time="2026-05-01T12:00:00", result_pct=-1.0, r_multiple=-1.0)]
    mjw._counter_build(snapshot, path, publish_recommendation_assets=False)
    mjw._saved_journal_seed(path)
    wb = load_workbook(path)
    cell = _calendar_month_cell(wb["P&L Calendar"], 2026, "May")
    cell.value = "-0.83%, -0.99R, 1 trade"
    original_style = tuple(cell._style)
    cal = wb["P&L Calendar"]
    _calendar_month_cell(cal, 2026, "June").value = "Authored reminder"
    _calendar_month_cell(cal, 2026, "July").value = '="Authored calculation"'
    _calendar_month_cell(cal, 2026, "August").value = "2.00%, +3.00R, 1 trade"
    wb.save(path)
    wb.close()
    existing = snapshot["items"][0]
    incoming = [
        dict(existing, id="may-win", close_time="2026-08-02T12:00:00", result_pct=2.0, r_multiple=3.0),
        dict(existing, id="may-test", close_time="2026-05-03T12:00:00", result_pct=9.0,
             r_multiple=8.0, is_test_trade=True),
    ]
    combined = {**snapshot, "items": [existing, *incoming]}
    for _ in range(2):
        result = update_master_journal_workbook_data_only(
            path, combined, preserve_existing_layout=True,
            publish_recommendation_assets=False, _new_row_ids={row["id"] for row in incoming},
        )
        assert result["ok"], result
        candidate = Path(result["candidate_path"])
        assert mjw.verify_saved_journal_workbook(candidate)["ok"]
        candidate.replace(path)
        wb = load_workbook(path)
        try:
            cell = _calendar_month_cell(wb["P&L Calendar"], 2026, "May")
            assert cell.value == "1.00%, +2.00R, 2 trades"
            assert _calendar_month_cell(wb["P&L Calendar"], 2026, "August").value is None
            assert tuple(cell._style) == original_style
            assert _calendar_month_cell(wb["P&L Calendar"], 2026, "June").value == "Authored reminder"
            assert _calendar_month_cell(wb["P&L Calendar"], 2026, "July").value == '="Authored calculation"'
        finally:
            wb.close()
        rows = mjw.read_master_journal_source(path)["items"]
        assert sorted(row["id"] for row in rows) == ["may-existing", "may-test", "may-win"]
    wb = load_workbook(path)
    cal = wb["P&L Calendar"]
    _calendar_month_cell(cal, 2026, "May").value = "-1.00%, -1.00R, 1 trade"
    _calendar_month_cell(cal, 2026, "August").value = "2.00%, +3.00R, 1 trade"
    wb.save(path)
    wb.close()
    assert mjw.verify_saved_journal_workbook(path)["error"] == "stale_pnl_calendar_month"

    wb = load_workbook(path)
    _, indexed, columns, _ = mjw._saved_journal_map(wb)
    wb["Trade Log"].cell(indexed["Trade Log"]["may-win"], columns["Trade Log"]["Open Time"]).value = "unknown"
    wb.save(path)
    wb.close()
    refreshed = update_master_journal_workbook_data_only(
        path, combined, preserve_existing_layout=True, publish_recommendation_assets=False,
    )
    assert refreshed["ok"], refreshed
    checked = mjw.verify_saved_journal_workbook(Path(refreshed["candidate_path"]))
    assert checked["ok"]
    assert checked["diagnostics"]["calendar_missing_open_time_row_ids"] == ["may-win"]


def test_pnl_calendar_net_r_persists_through_preservation_refresh(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(mjw, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(mjw, "REPORT_MIN_END_YEAR", 2026)
    snapshot = sample_snapshot()
    snapshot["items"] = [dict(snapshot["items"][0]), dict(snapshot["items"][1])]
    snapshot["items"][1]["close_time"] = "2026-05-02T02:00:00Z"
    path = tmp_path / "calendar-net-r-preservation.xlsx"
    mjw._counter_build(snapshot, path, publish_recommendation_assets=False)
    mjw._saved_journal_seed(path)

    wb = load_workbook(path, data_only=False)
    assert _calendar_month_cell(wb["P&L Calendar"], 2026, "May").value == "1.20%, +0.40R, 2 trades"
    dashboard = wb[STATS1_SHEET]
    dashboard["AZ100"] = "=1+1"
    dashboard["AZ101"] = "Manual reference"
    dashboard["AZ101"].hyperlink = "https://example.invalid/calendar-manual"
    dashboard["AZ101"].font = Font(name="Calibri", size=12, bold=True, color="123456")
    dashboard.row_dimensions[101].height = 27
    sheet_order = list(wb.sheetnames)
    wb.save(path)
    wb.close()

    previous_width = None
    for _refresh in range(2):
        result = update_master_journal_workbook_data_only(
            path,
            snapshot,
            preserve_existing_layout=True,
            publish_recommendation_assets=False,
        )
        assert result["ok"] is True
        candidate = Path(result["candidate_path"])
        checked = load_workbook(candidate, data_only=False)
        try:
            assert list(checked.sheetnames) == sheet_order
            cal = checked["P&L Calendar"]
            may = _calendar_month_cell(cal, 2026, "May")
            assert may.value == "1.20%, +0.40R, 2 trades"
            assert cal.freeze_panes == "B2"
            assert cal.auto_filter.ref == "A1:B13"
            assert checked[STATS1_SHEET]["AZ100"].value == "=1+1"
            manual = checked[STATS1_SHEET]["AZ101"]
            assert manual.value == "Manual reference"
            assert manual.hyperlink.target == "https://example.invalid/calendar-manual"
            assert manual.font.bold is True
            assert manual.font.color.rgb.endswith("123456")
            assert checked[STATS1_SHEET].row_dimensions[101].height == 27
            current_width = cal.column_dimensions["B"].width
            assert previous_width is None or current_width == previous_width
            previous_width = current_width
        finally:
            checked.close()
        candidate.replace(path)
        reopened_formula = load_workbook(path, data_only=False)
        reopened_values = load_workbook(path, data_only=True)
        try:
            assert reopened_formula[STATS1_SHEET]["AZ100"].value == "=1+1"
            assert reopened_values[STATS1_SHEET]["AZ100"].value is None
            assert _calendar_month_cell(reopened_formula["P&L Calendar"], 2026, "May").value == may.value
            assert any(
                cell.value == pytest.approx(10.123456789)
                for row in reopened_values[STATS2_SHEET].iter_rows()
                for cell in row
                if isinstance(cell.value, (int, float))
            )
        finally:
            reopened_formula.close()
            reopened_values.close()


def test_early_trade_folder_identity_survives_replay_concurrency_and_journal_reuse(tmp_path: Path, monkeypatch):
    import subprocess
    import sys
    import json

    monkeypatch.setattr(mjw, "REPO_ROOT", tmp_path)
    forex, crypto = tmp_path / "Forex", tmp_path / "Crypto"
    (forex / "2025" / "DECEMBER" / "F0007 EURUSD").mkdir(parents=True)
    (crypto / "2025" / "DECEMBER" / "C0004 BTC").mkdir(parents=True)
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex))
    monkeypatch.setenv("TRADING_JOURNAL_CRYPTO_ROOT", str(crypto))
    wb = Workbook()
    ws = wb.active
    ws.title = "Trade Log"
    ws.append(["Trade Number", "Row ID"])
    ws.append(["C9", "prior-workbook-row"])
    workbook = tmp_path / "minimal.xlsx"
    wb.save(workbook)
    wb.close()

    def entry(order, *, asset="crypto", **extra):
        return dict(id=order, broker="bybit" if asset == "crypto" else "oanda",
                    account="demo", account_id="acct" if asset != "crypto" else "",
                    category="linear" if asset == "crypto" else "forex", asset_class=asset,
                    symbol="BTCUSDT" if asset == "crypto" else "EUR_USD", order_id=order,
                    open_time="2026-01-31T23:00:00Z", is_test_trade=False, **extra)

    # Actual competing processes share the production OS lock and durable state.
    script = '''
import json, sys, time
from pathlib import Path
from tools import master_journal_workbook as m
m.REPO_ROOT = Path(sys.argv[1])
row = json.loads(sys.argv[2])
ready = m.REPO_ROOT / (row['id'] + '.ready')
ready.touch()
while not (m.REPO_ROOT / 'go').exists(): time.sleep(.01)
m.assign_trade_numbers_and_create_folders([row], workbook_path=Path(sys.argv[3]))
(m.REPO_ROOT / (row['id'] + '.result')).write_text(json.dumps(row))
'''
    children = []
    try:
        for row in (entry("early"), entry("journal", source="bybit")):
            children.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path), json.dumps(row), str(workbook)], cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        import time
        deadline = time.monotonic() + 20
        while not all((tmp_path / (name + ".ready")).exists() for name in ("early", "journal")):
            assert time.monotonic() < deadline, "allocation children failed to start"
            time.sleep(.02)
        (tmp_path / "go").touch()
        for child in children:
            out, err = child.communicate(timeout=25)
            assert child.returncode == 0, out + err
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    a, b = [json.loads((tmp_path / (name + ".result")).read_text()) for name in ("early", "journal")]
    assert {a["trade_number"], b["trade_number"]} == {"C10", "C11"}
    assert Path(a["trade_folder"]).parent == crypto / "2026" / "JANUARY"
    screenshot = Path(a["trade_folder"]) / "chart.png"
    screenshot.write_bytes(b"existing screenshot")
    later = entry("early")
    later.update(id="changed-close-row", open_time="2027-02-01", close_time="2027-03-02")
    mjw._TRADE_FOLDER_INDEX_CACHE.clear()
    mjw.apply_early_trade_folder_allocations([later])
    assert later["trade_number"] == a["trade_number"]
    result = mjw.assign_trade_numbers_and_create_folders([later], workbook_path=workbook)
    assert result["assigned_count"] == 0 and later["trade_folder"] == a["trade_folder"]
    link, reason = mjw.resolve_trade_folder_link(a["trade_number"].replace("C", "C000"), open_time="2027-02-01", crypto_root=crypto, forex_root=forex)
    assert reason is None and Path(a["trade_folder"]).name in __import__('urllib.parse', fromlist=['unquote']).unquote(link)
    assert screenshot.read_bytes() == b"existing screenshot"

    # Crash after rename but before the ready state is committed: the marker is evidence.
    save = mjw._save_trade_allocations
    crashed = {"once": False}
    def crash_once(state):
        if not crashed["once"] and any(r["row_id"] == "crash" and r["status"] == "ready" for r in state.values()):
            crashed["once"] = True
            raise OSError("simulated post-mkdir crash")
        save(state)
    monkeypatch.setattr(mjw, "_save_trade_allocations", crash_once)
    row = entry("crash")
    assert mjw.assign_trade_numbers_and_create_folders([row])["assigned_count"] == 0
    assert "trade_number" not in row
    reserved = next(r for r in mjw._load_trade_allocations().values() if r["row_id"] == "crash")
    assert reserved["status"] == "reserved" and Path(reserved["folder"]).is_dir()
    monkeypatch.setattr(mjw, "_save_trade_allocations", save)
    mjw.assign_trade_numbers_and_create_folders([row])
    assert row["trade_number"] == reserved["trade_number"]

    # Unavailable configured root remains pending; no alternate root or false number.
    absent = tmp_path / "temporarily-offline"
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(absent))
    fx = entry("fx", asset="forex")
    mjw.assign_trade_numbers_and_create_folders([fx])
    assert "trade_number" not in fx and not absent.exists()
    monkeypatch.setenv("TRADING_JOURNAL_FOREX_ROOT", str(forex))
    mjw.assign_trade_numbers_and_create_folders([fx])
    assert fx["trade_number"] == "F8"

    materialize = mjw._materialize_trade_folder
    def fail_creation(record):
        if record["row_id"] == "blocked":
            raise PermissionError("temporary sync folder failure")
        materialize(record)
    monkeypatch.setattr(mjw, "_materialize_trade_folder", fail_creation)
    blocked = entry("blocked")
    mjw.assign_trade_numbers_and_create_folders([blocked])
    record = next(r for r in mjw._load_trade_allocations().values() if r["row_id"] == "blocked")
    assert "trade_number" not in blocked
    unowned = Path(record["folder"])
    unowned.mkdir(parents=True)
    (unowned / "keep.png").write_bytes(b"do not steal")
    monkeypatch.setattr(mjw, "_materialize_trade_folder", materialize)
    mjw.assign_trade_numbers_and_create_folders([blocked])
    assert "trade_number" not in blocked and (unowned / "keep.png").read_bytes() == b"do not steal"
    another = entry("after-cancel")
    mjw.assign_trade_numbers_and_create_folders([another])
    assert another["trade_number"] != record["trade_number"]
    test = entry("test")
    test["is_test_trade"] = "Yes"
    assert mjw.assign_trade_numbers_and_create_folders([test])["skipped_test"] == 1
    assert "trade_number" not in test
    wrong = entry("early")
    wrong["account"] = "live"
    mjw.apply_early_trade_folder_allocations([wrong])
    assert "trade_number" not in wrong


def test_future_commission_cashflows_survive_trade_log_write_and_readback(tmp_path, monkeypatch):
    import socket
    import threading
    def forbidden(*a, **k):
        pytest.fail("synthetic workbook reached network/background work")
    monkeypatch.setattr(socket.socket,"connect",forbidden)
    monkeypatch.setattr(threading.Thread,"start",forbidden)
    monkeypatch.setattr(mjw,"REPORT_START_YEAR",2026)
    monkeypatch.setattr(mjw,"REPORT_MIN_END_YEAR",2026)
    monkeypatch.setattr(mjw,"assign_trade_numbers_and_create_folders",lambda *a,**k:{})
    monkeypatch.setattr(mjw,"resolve_trade_folder_link",lambda *a,**k:(None,"fixture"))
    snapshot=sample_snapshot()
    template=deepcopy(snapshot["items"][0])
    template.pop("analysis_balance_after_trade", None)
    rows=[]
    for i,(amount,convention,expected) in enumerate([(1,"bybit_fee_cost",-1),(-.25,"bybit_fee_cost",.25),
            (.75,"bybit_fee_cost",-.75),(0,"bybit_fee_cost",None),(None,"native_signed",None),
            (-1,"native_signed",-1),(.25,"native_signed",.25)]):
        row=dict(template,id=f"cashflow-{i}",trade_number=f"F{i+1}",commission=amount,fees=amount,
                 net_profit=9.25,realized_pnl=9.25,result_pct=1.25,r_multiple=.5,balance_after_trade=109.25,
                 metrics={"commission_input_convention":convention})
        assert mjw._trade_log_row_values(row)["Commission"] == (expected if expected is not None else "")
        rows.append(row)
    legacy=dict(template,id="historical",trade_number="F8",commission=4.5,notes="keep historical",metrics={})
    snapshot["items"]=[*rows,legacy]
    path=tmp_path/"commission.xlsx"
    build_master_journal_workbook(snapshot,path,publish_recommendation_assets=False)
    wb=load_workbook(path);ws=wb["Trade Log"];headers=_trade_log_header_map(ws)
    legacy_number=_trade_log_row_by_id(ws,"historical")
    ws.cell(legacy_number,headers["Notes"]).font=Font(name="Verdana",bold=True,color="123456")
    ws.cell(legacy_number,1).hyperlink="https://example.invalid/retained"
    extra=wb.create_sheet("Preserved");extra["A1"]="=2+3";extra["B2"]="neighbour"
    extra["B2"].fill=PatternFill("solid",fgColor="112233")
    ws.row_dimensions[legacy_number].height=29
    wb.save(path)
    before=mjw._incremental_trade_log_preservation_signature(ws)
    legacy_style=copy(ws.cell(legacy_number,headers["Notes"])._style)
    wb.close()
    initial={r["id"]:r for r in read_master_journal_source(path)["items"]}
    for i,expected in enumerate((-1,.25,-.75,None,None,-1,.25)):
        actual=initial[f"cashflow-{i}"]
        assert actual["commission"]==expected
        assert actual["net_profit"]==9.25 and actual["result_pct"]==1.25 and actual["r_multiple"]==.5
        assert actual["balance_after_trade"]==109.25
        assert mjw.project_commission_cashflow(actual)==actual
    # Update and append use the same projection, with a canonical reload between writes.
    changed=dict(rows[0],commission=-.25,metrics={"commission_input_convention":"bybit_fee_cost"})
    appended=dict(rows[1],id="appended",trade_number="F9")
    result=update_master_journal_workbook_incremental(path,[changed,appended],expected_survivor_row_ids=[r["id"] for r in [*rows,legacy,appended]])
    assert result["ok"] and result["inserted_row_ids"]==["appended"]
    reloaded={r["id"]:r for r in read_master_journal_source(path)["items"]}
    assert reloaded["cashflow-0"]["commission"]==.25 and reloaded["appended"]["commission"]==.25
    result=update_master_journal_workbook_incremental(path,[reloaded["cashflow-0"]])
    assert result["ok"]
    # Ordinary data-only writer also keeps signed canonical inputs stable.
    snapshot["items"]=list(reloaded.values())
    result=update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,publish_recommendation_assets=False)
    assert result["ok"]
    mjw.os.replace(result["candidate_path"],path)
    final={r["id"]:r for r in read_master_journal_source(path)["items"]}
    for rid,row in reloaded.items():
        for field in ("commission","net_profit","result_pct","r_multiple","balance_after_trade"):
            assert final[rid][field]==row[field]
    wb=load_workbook(path);ws=wb["Trade Log"]
    assert ws.cell(_trade_log_row_by_id(ws,"historical"),headers["Notes"])._style==legacy_style
    assert ws.cell(_trade_log_row_by_id(ws,"historical"),1).hyperlink.target=="https://example.invalid/retained"
    assert wb["Preserved"]["A1"].value=="=2+3" and wb["Preserved"]["B2"].value=="neighbour"
    assert wb["Preserved"]["B2"].fill.fgColor.rgb=="00112233"
    assert ws.row_dimensions[_trade_log_row_by_id(ws,"historical")].height==29
    before_balance=mjw._incremental_trade_log_preservation_signature(ws);wb.close()
    result=update_master_journal_workbook_incremental(path,[],account_balance={"account_label":"BYBIT","balance":4321.25,"currency":"USDT","as_of":"2026-05-10T12:00:00Z","balance_source":"trade_timeline"})
    assert result["ok"]
    wb=load_workbook(path)
    assert mjw._incremental_trade_log_preservation_signature(wb["Trade Log"])==before_balance
    wb.close()

def test_historical_commission_package_repair_preserves_workbook(tmp_path):
    import hashlib
    import zipfile
    import re
    import xml.etree.ElementTree as ET
    import tools.master_journal_workbook as mjw
    from openpyxl import Workbook, load_workbook
    wb=Workbook();ws=wb.active;ws.title='Trade Log'
    for c,h in enumerate(['Row ID','Commission','Other','Formula'],1):ws.cell(1,c,h)
    updates=[]
    for n,before,after in [(8,3,-3),(9,-2,2),(10,None,-1),(11,1,0),(12,None,0)]:
        rid='native-'+str(n);ws.cell(n,1,rid);ws.cell(n,2,before);ws.cell(n,2).number_format='0.0000';ws.cell(n,3,'');ws.cell(n,4,'=1+2')
        updates.append({'id':rid,'before':{'commission':before},'after':{'commission':after}})
    ws['A8'].hyperlink='https://example.invalid/keep';ws['A8'].style='Hyperlink';ws.row_dimensions[8].height=29
    source=tmp_path/'source.xlsx';candidate=tmp_path/'candidate.xlsx';wb.save(source);wb.close()
    with zipfile.ZipFile(source) as z:infos=z.infolist();parts={i.filename:z.read(i.filename) for i in infos}
    parts['xl/worksheets/sheet1.xml']=parts['xl/worksheets/sheet1.xml'].replace(b'<f>1+2</f><v />',b'<f>1+2</f><v>3</v>').replace(b'<f>1+2</f><v></v>',b'<f>1+2</f><v>3</v>').replace(b'<c r="B10" s="1" t="n"></c>',b'<c r="B10" s="1" t="n"/>')
    with zipfile.ZipFile(source,'w') as z:
        for i in infos:z.writestr(i,parts[i.filename])
    result=mjw.prepare_historical_commission_package(source,candidate,updates,expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
    ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(source) as a,zipfile.ZipFile(candidate) as b:
        assert a.namelist()==b.namelist()
        for i in a.infolist():
            x,y=a.read(i.filename),b.read(i.filename)
            assert i.date_time==b.getinfo(i.filename).date_time and i.external_attr==b.getinfo(i.filename).external_attr
            if i.filename==result['part']:
                old,new=ET.fromstring(x),ET.fromstring(y)
                for tree in (old,new):
                    for row in tree.findall('s:sheetData/s:row',ns):
                        for cell in list(row):
                            if cell.get('r') in result['changed_cells']:row.remove(cell)
                assert ET.tostring(old)==ET.tostring(new)
            else:assert x==y
    wb=load_workbook(candidate,data_only=True);assert [wb['Trade Log'].cell(n,2).value for n in range(8,13)]==[-3,2,-1,None,None];assert wb['Trade Log']['D8'].value==3;wb.close()
    bad=[{'id':'native-8','before':{'commission':99},'after':{'commission':-99}}]
    with pytest.raises(ValueError,match='revision'):
        mjw.prepare_historical_commission_package(source,tmp_path/'bad.xlsx',bad,expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest())

def test_legacy_commission_conventions_survive_write_readback(tmp_path, monkeypatch):
    import sys, importlib.util, socket, threading
    svc=sys.modules.get('render_master_service_journal_crud')
    if svc is None:
        spec=importlib.util.spec_from_file_location('render_master_service_journal_crud',Path(__file__).with_name('test_master_service_trading_journal_crud.py'))
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);svc=module.master_service
    else:
        # The service module is registered by the existing CRUD fixture loader.
        svc=svc
    def forbidden(*a,**k):pytest.fail('Legacy workbook fixture crossed an application boundary')
    monkeypatch.setattr(svc,'_journal_transaction_lock_path',lambda _p:tmp_path/'transaction.lock')
    monkeypatch.setattr(svc,'_master_journal_path',lambda:tmp_path/'legacy.xlsx')
    for name in ('TRADING_JOURNAL_PATH','TRADING_JOURNAL_SQLITE_PATH','TRADING_JOURNAL_IMPORT_CACHE_PATH','TRADING_JOURNAL_VIEW_CACHE_PATH','TRADING_JOURNAL_RESYNC_CACHE_PATH','TRADING_JOURNAL_DERIVED_REFRESH_STATE_PATH','TRADING_JOURNAL_STATE_PATH','TRADING_JOURNAL_SYNC_STATE_PATH'):
        monkeypatch.setattr(svc,name,tmp_path/(name+'.fixture'))
    monkeypatch.setattr(svc,'_schedule_dropbox_upload_state_backup',forbidden)
    monkeypatch.setattr(socket.socket,'connect',forbidden);monkeypatch.setattr(threading.Thread,'start',forbidden)
    monkeypatch.setattr(mjw,'REPORT_START_YEAR',2026);monkeypatch.setattr(mjw,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(mjw,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    monkeypatch.setattr(mjw,'resolve_trade_folder_link',lambda *a,**k:(None,'fixture'))
    snapshot=sample_snapshot();template=deepcopy(snapshot['items'][0]);template.pop('analysis_balance_after_trade',None)
    cases=[(4.,'legacy_expense_only',-4.),(-2.,'legacy_expense_only',-2.),(.25,'native_signed',.25),(-.35,'bybit_fee_cost',.35),(.21623566,'native_signed',.21623566)]
    rows=[]
    for i,(amount,convention,expected) in enumerate(cases):
        rows.append(dict(template,id='legacy-'+str(i),trade_number='F'+str(i+1),open_time='2020-01-01T10:00:00',close_time='2020-01-01T11:00:00',commission=amount,fees=amount,
            net_profit=9.25,realized_pnl=9.25,result_pct=1.25,r_multiple=.5,balance_after_trade=109.25,metrics={'commission_input_convention':convention}))
    snapshot['items']=rows;path=tmp_path/'legacy.xlsx'
    assert svc._reserve_master_journal_workbook_sync(path,'legacy-fixture','test',wait_seconds=0) is None
    try:
        build_master_journal_workbook(snapshot,path,publish_recommendation_assets=False)
        wb=load_workbook(path);ws=wb['Trade Log'];headers=_trade_log_header_map(ws);number=_trade_log_row_by_id(ws,'legacy-0')
        ws.cell(number,headers['Notes']).font=Font(name='Verdana',bold=True,color='123456');style=copy(ws.cell(number,headers['Notes'])._style)
        ws.cell(number,1).hyperlink='https://example.invalid/retained';extra=wb.create_sheet('Adjacent');extra['A1']='=2+3';extra['B2']='keep';wb.save(path);wb.close()
        reloaded={r['id']:r for r in read_master_journal_source(path)['items']}
        for i,(_,_,expected) in enumerate(cases):
            row=reloaded['legacy-'+str(i)];assert row['commission']==expected
            assert [row[k] for k in ('net_profit','result_pct','r_multiple','balance_after_trade')]==[9.25,1.25,.5,109.25]
        updated=update_master_journal_workbook_incremental(path,list(reloaded.values()))
        assert updated['ok']
        snapshot['items']=list(reloaded.values());out=update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,publish_recommendation_assets=False);assert out['ok'];mjw.os.replace(out['candidate_path'],path)
        final={r['id']:r for r in read_master_journal_source(path)['items']}
        for rid,row in reloaded.items():
            for key in ('commission','net_profit','result_pct','r_multiple','balance_after_trade'):assert final[rid][key]==row[key]
        wb=load_workbook(path);ws=wb['Trade Log'];number=_trade_log_row_by_id(ws,'legacy-0')
        assert ws.cell(number,headers['Notes'])._style==style and ws.cell(number,1).hyperlink.target=='https://example.invalid/retained'
        assert wb['Adjacent']['A1'].value=='=2+3' and wb['Adjacent']['B2'].value=='keep';wb.close()
    finally:svc._release_master_journal_workbook_sync()

def test_test_trade_row_fill_survives_generation_incremental_and_preservation(tmp_path, monkeypatch):
    monkeypatch.setattr(mjw, '_trade_allocation_state_path', lambda: tmp_path/'allocations.json')
    monkeypatch.setattr(mjw, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(mjw, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setenv('TRADING_JOURNAL_FOREX_ROOT', str(tmp_path/'fx'))
    monkeypatch.setenv('TRADING_JOURNAL_CRYPTO_ROOT', str(tmp_path/'crypto'))
    # Accepted representations and all outcomes, plus demo/nontrade controls.
    wb=Workbook(); ws=wb.active;ws.title='Trade Log'
    for values in mjw._trade_log_three_row_header_values(): ws.append(values)
    headers=mjw._trade_log_header_map(ws)
    flags=[True,1,1.0,'YES',' y ','true','1',False,'no',2]
    for row, flag in enumerate(flags,4):
        ws.cell(row,headers['Row Type'],'trade');ws.cell(row,headers['Test'],flag)
        pnl=[3,-2,0,None][(row-4)%4]
        ws.cell(row,headers['Net P/L'],pnl)
        ws.cell(row,headers['Account'],'DEMO')
    ws.cell(14,headers['Row Type'],'cashflow');ws.cell(14,headers['Test'],'yes')
    ws.cell(14,1).fill=PatternFill('solid',fgColor=PROFIT_FILL)
    mjw._apply_trade_log_win_loss_direct_row_fills(ws)
    for row in range(4,11): assert mjw._cell_fill_rgb(ws.cell(row,1)) == 'EAF4FF'
    assert mjw._cell_fill_rgb(ws.cell(14,1)) == PROFIT_FILL
    for row in range(11,14): assert mjw._cell_fill_rgb(ws.cell(row,1)) != 'EAF4FF'
    for row in range(4,8): ws.cell(row,headers['Test'],False)
    mjw._apply_trade_log_win_loss_direct_row_fills_for_rows(ws,range(4,8))
    assert [mjw._cell_fill_rgb(ws.cell(r,1)) for r in range(4,8)] == [PROFIT_FILL,LOSS_FILL,'000000','000000']
    wb.close()
    snapshot=sample_snapshot();snapshot['items'][0]['is_test_trade']=True
    path=tmp_path/'flows.xlsx'
    build_master_journal_workbook(snapshot,path,publish_recommendation_assets=False)
    wb=load_workbook(path);ws=wb['Trade Log'];r=_trade_log_row_by_id(ws,'t1')
    assert mjw._cell_fill_rgb(ws.cell(r,1)) == 'EAF4FF'
    ws.cell(r,headers['Notes']).comment=Comment('preserve','tester')
    # An authored warning keeps its exact priority and survives generated refreshes.
    warning=FormulaRule(formula=['TRUE'],fill=PatternFill('solid',fgColor='FFF2CC'),stopIfTrue=True)
    warning.priority=77;ws.conditional_formatting.add(f'B{r}',warning)
    mjw._apply_trade_log_recommendation_conditional_formatting(ws,4,5,headers)
    before=mjw._conditional_formatting_contract(ws)
    style=copy(ws.cell(r,1)._style);link=copy(ws.cell(r,1).hyperlink)
    wb.save(path);wb.close()
    changed=dict(snapshot['items'][0]);changed['is_test_trade']=False
    appended=dict(snapshot['items'][1],id='job15-new',is_test_trade=True,net_profit=0)
    result=update_master_journal_workbook_incremental(path,[changed,appended])
    assert result['ok']
    snapshot['items']=[changed,snapshot['items'][1],appended]
    wb=load_workbook(path);ws=wb['Trade Log']
    assert mjw._cell_fill_rgb(ws.cell(_trade_log_row_by_id(ws,'t1'),1)) == PROFIT_FILL
    assert mjw._cell_fill_rgb(ws.cell(_trade_log_row_by_id(ws,'job15-new'),1)) == 'EAF4FF'
    assert mjw._conditional_formatting_contract(ws) == before
    now=copy(ws.cell(r,1)._style);now.fillId=style.fillId
    assert now == style and ws.cell(r,1).hyperlink == link
    wb.close()
    result=update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,publish_recommendation_assets=False)
    assert result['ok'];candidate=Path(result['candidate_path'])
    wb=load_workbook(candidate);ws=wb['Trade Log']
    assert mjw._cell_fill_rgb(ws.cell(_trade_log_row_by_id(ws,'job15-new'),1)) == 'EAF4FF'
    assert mjw._cell_fill_rgb(ws.cell(_trade_log_row_by_id(ws,'t1'),1)) == PROFIT_FILL
    assert mjw._conditional_formatting_contract(ws) == before
    for key,rules in ws.conditional_formatting._cf_rules.items():
        for rule in rules:
            if mjw._is_generated_trade_log_win_loss_row_rule(rule,str(key.sqref)):
                assert ',NOT(OR(' in rule.formula[0]
    wb.close()


def test_test_trade_fill_package_patch_preserves_workbook(tmp_path):
    wb=Workbook();ws=wb.active;ws.title='Trade Log'
    for values in mjw._trade_log_three_row_header_values():ws.append(values)
    headers=mjw._trade_log_header_map(ws)
    for row,(flag,pnl,kind) in enumerate([('yes',4,'trade'),(True,-2,'trade'),(1,0,'trade'),('y',None,'trade'),('no',4,'trade'),('yes',3,'cashflow')],4):
        for col in range(1,len(TRADE_LOG_HEADERS)+1):
            c=ws.cell(row,col);c.fill=PatternFill('solid',fgColor=PROFIT_FILL)
        for h,v in [('Row ID',f'id-{row}'),('Row Type',kind),('Test',flag),('Net P/L',pnl)]:ws.cell(row,headers[h],v)
    ws['A4']='F1';ws['A4'].hyperlink='../retained';ws['A4'].font=Font(color='0000FF',underline='single')
    ws['A4'].comment=Comment('retain','tester');ws['A4'].number_format='@'
    ws['A4'].border=Border(bottom=Side(style='double'));ws['A4'].alignment=Alignment(horizontal='left')
    ws.row_dimensions[4].height=29;ws.column_dimensions['B'].width=23;ws.freeze_panes='B4'
    wb.create_sheet('Other')['A1']='=1+2'
    # Legacy generated rules and a specific warning; priorities must not change.
    typ=get_column_letter(headers['Row Type']);net=get_column_letter(headers['Net P/L'])
    for direction,color,priority in [('>',PROFIT_FILL,2),('<',LOSS_FILL,3)]:
        rule=FormulaRule(formula=[f'AND(${typ}4="trade",${net}4{direction}0)'],fill=PatternFill('solid',fgColor=color),stopIfTrue=True)
        rule.priority=priority;ws.conditional_formatting.add(f'A4:{get_column_letter(len(headers))}9',rule)
    warning=FormulaRule(formula=['TRUE'],fill=PatternFill('solid',fgColor='FFF2CC'));warning.priority=1
    ws.conditional_formatting.add('B4',warning)
    path=tmp_path/'original.xlsx';candidate=tmp_path/'candidate.xlsx';wb.save(path);wb.close()
    original=path.read_bytes();digest=hashlib.sha256(original).hexdigest()
    with pytest.raises(RuntimeError,match='hash changed'):
        mjw.prepare_test_trade_fill_package(path,candidate,expected_sha256='stale')
    assert not candidate.exists() and path.read_bytes() == original
    result=mjw.prepare_test_trade_fill_package(path,candidate,expected_sha256=digest)
    assert len(result['marked_rows']) == 4 and len(result['generated_rules']) == 2
    with zipfile.ZipFile(path) as before,zipfile.ZipFile(candidate) as after:
        assert before.namelist() == after.namelist()
        for name in before.namelist():
            if name not in {result['part'],'xl/styles.xml'}:assert before.read(name) == after.read(name)
        ns={'s':mjw._SPREADSHEETML_NAMESPACE}
        a=ET.fromstring(before.read('xl/styles.xml'));b=ET.fromstring(after.read('xl/styles.xml'))
        for table in ('fills','cellXfs'):
            old=a.find('s:'+table,ns);new=b.find('s:'+table,ns)
            assert [ET.tostring(n) for n in old] == [ET.tostring(n) for n in list(new)[:len(old)]]
    before=load_workbook(path);after=load_workbook(candidate)
    for row in range(4,10):
        for col in range(1,len(headers)+1):
            a=before['Trade Log'].cell(row,col);b=after['Trade Log'].cell(row,col)
            assert a.value == b.value and a.hyperlink == b.hyperlink and a.comment == b.comment
            old=copy(a._style);new=copy(b._style);new.fillId=old.fillId;assert old == new
            assert mjw._cell_fill_rgb(b) == ('EAF4FF' if row<8 else PROFIT_FILL)
    assert mjw._conditional_formatting_contract(before['Trade Log']) == mjw._conditional_formatting_contract(after['Trade Log'])
    sheet=after['Trade Log']
    mjw._apply_trade_log_win_loss_row_formatting(sheet)
    mjw._apply_trade_log_win_loss_row_formatting(sheet)
    generated=[rule for key,rules in sheet.conditional_formatting._cf_rules.items() for rule in rules
               if mjw._is_generated_trade_log_win_loss_row_rule(rule,str(key.sqref))]
    assert len(generated) == 2
    assert {('profit' if '>0,' in rule.formula[0] else 'loss'):rule.priority for rule in generated} == {'profit':2,'loss':3}
    before.close();after.close()
    noop=mjw.prepare_test_trade_fill_package(candidate,tmp_path/'noop.xlsx',expected_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest())
    assert noop['noop'] and not (tmp_path/'noop.xlsx').exists()
    assert path.read_bytes() == original


# Job 3: deliberately small, existing-workbook fixtures; no archive or broker IO.
def _counter_trend_fixture(path):
    wb=Workbook(); ws=wb.active;ws.title='Trade Log'
    old_headers=list(mjw.PRE_COUNTER_TREND_TRADE_LOG_HEADERS)
    for values in mjw._trade_log_three_row_header_values_for(old_headers):ws.append(values)
    for col,header in enumerate(old_headers,1):ws.merge_cells(start_row=2 if header in mjw.MOVE_TO_FIELD_MAP else 1,end_row=3,start_column=col,end_column=col)
    headers=mjw._trade_log_header_map(ws)
    rows=sample_snapshot()['items']
    rows += [dict(rows[0],id='unknown',symbol='USDJPY'),dict(rows[0],id='test',is_test_trade=True),dict(rows[0],id='cash',row_type='cashflow'),dict(rows[0],id='reval',row_type='monthly_aud_reval')]
    for n,row in enumerate(rows,4):
        values=mjw._trade_log_row_values(row)
        for label,col in headers.items():ws.cell(n,col,values.get(label))
    ws.column_dimensions['AX'].hidden=True
    ws.freeze_panes='G4';ws['BA1']='Authored extra';ws['BA4']='=1+2';ws['BA4'].hyperlink='https://example.invalid/keep';ws['BA4'].comment=Comment('keep','author');ws['BA4'].font=Font(bold=True,color='FF123456');ws.column_dimensions['BA'].width=27
    ws.auto_filter.ref=f'A3:AX{ws.max_row}'
    st=wb.create_sheet('STATS1');st.append(['Metric','Overall','FX','Crypto']);st.append(['Trades',3,2,1])
    sy=wb.create_sheet('SYMBOLS');hr=mjw.INSTRUMENT_AVERAGES_FILTER_HEADER_ROW;dr=mjw.INSTRUMENT_AVERAGES_DATA_START_ROW
    for c,v in enumerate(['Symbol','Market','Trades'],1):sy.cell(hr,c,v)
    for r,values in enumerate([['EURUSD','FX',1],['BTCUSDT','Crypto',1],['USDJPY','FX',1]],dr):
        for c,v in enumerate(values,1):sy.cell(r,c,v)
    yr=wb.create_sheet('YEARLY REPORT');yr.append(['Metric',2026]);yr.append(['Trades',3])
    mo=wb.create_sheet('2026');mo.append(['Metric']+list(range(1,13)));mo.append(['Trades']+[0]*12)
    wb.save(path);wb.close();return rows


def _counter_position_fixture(path):
    rows=_counter_trend_fixture(path)
    wb=load_workbook(path);st=wb['STATS1'];sy=wb['SYMBOLS']
    for r in range(3,139):
        st.cell(r,1,'Counter Trend' if r==137 else 'Timeframe' if r==96 else 'row'+str(r))
        st.cell(r,6,'authored'+str(r));st.row_dimensions[r].height=14+r/100
        st.cell(r,6).font=Font(name='Arial',size=9+r%4,bold=True)
    st['F137']='=1+2';st['F137'].comment=Comment('move row','tester');st['F137'].hyperlink='https://example.invalid/row'
    for c in range(4,51):
        sy.cell(2,c,'Counter Trend' if c==49 else 'column'+str(c))
        sy.cell(3,c,c);sy.cell(3,c).font=Font(name='Courier New',italic=True)
        sy.cell(3,c).number_format='0.000';sy.column_dimensions[get_column_letter(c)].width=10+c/10
    sy['C1']='Trades';sy['C2']=None;sy.merge_cells('C1:C2')
    sy['C1'].font=Font(name='Arial',bold=True);sy['C1'].fill=PatternFill('solid',fgColor='DDDDEE')
    sy['C1'].border=Border(left=Side(style='medium'),bottom=Side(style='thin'));sy['C1'].alignment=Alignment(wrap_text=True,horizontal='center')
    sy['AW3'].comment=Comment('move column','tester');sy['AW3'].hyperlink='https://example.invalid/column'
    sy.auto_filter.ref='A2:AX5';sy.auto_filter.add_filter_column(48,['49'])
    sy.freeze_panes='B3';st.freeze_panes='B4'
    st['G137']='=F137';sy['AW4']='=AW3'
    sy.conditional_formatting.add('AW3:AW5',FormulaRule(formula=['AW3>0']))
    dv=DataValidation(type='whole',formula1='0',formula2='100');dv.add('AW3:AW5');sy.add_data_validation(dv)
    other=wb.create_sheet('Unrelated');other['A1']="='STATS1'!F137+'SYMBOLS'!AW3";other['B2']='untouched';other.merge_cells('C3:D4')
    wb.save(path);wb.close()
    # Preserve genuine existing cached formula results through both permutations.
    with zipfile.ZipFile(path) as z:infos=[copy(i) for i in z.infolist()];payloads={i.filename:z.read(i.filename) for i in infos}
    for name,data in list(payloads.items()):
        if name.endswith('.xml'):payloads[name]=re.sub(rb'(<f>1\+2</f>)<v(?:\s*/>|></v>)',rb'\1<v>3</v>',data)
    with zipfile.ZipFile(path,'w') as z:
        for info in infos:z.writestr(info,payloads[info.filename])
    return rows


def test_counter_trend_stats_positions_package_preserves_records(tmp_path):
    path=tmp_path/'before.xlsx';_counter_position_fixture(path);out=tmp_path/'after.xlsx'
    result=mjw._position_counter_trend_summary_package(path,out)
    assert result['row_mapping']=={137:96,**{r:r+1 for r in range(96,137)}}
    assert result['column_mapping']=={49:32,**{c:c+1 for c in range(32,49)}}
    before=load_workbook(path);after=load_workbook(out)
    for r in range(1,139):
        dest=result['row_mapping'].get(r,r)
        assert before['STATS1'].row_dimensions[r].height==after['STATS1'].row_dimensions[dest].height
        for c in range(1,7):
            a,b=before['STATS1'].cell(r,c),after['STATS1'].cell(dest,c)
            assert a.value==b.value and a._style==b._style and a.comment==b.comment
            if a.hyperlink:assert a.hyperlink.target==b.hyperlink.target
    assert after['STATS1']['G96'].value=='=F96'
    assert after['SYMBOLS']['AF4'].value=='=AF3'
    for c in range(1,51):
        dest=result['column_mapping'].get(c,c)
        assert before['SYMBOLS'].column_dimensions[get_column_letter(c)].width==after['SYMBOLS'].column_dimensions[get_column_letter(dest)].width
        assert before['SYMBOLS'].cell(3,c).value==after['SYMBOLS'].cell(3,dest).value
        assert before['SYMBOLS'].cell(3,c)._style==after['SYMBOLS'].cell(3,dest)._style
    sy=after['SYMBOLS'];assert sy['AF1'].value=='Counter Trend' and sy['AF2'].value is None
    assert 'AF1:AF2' in {str(r) for r in sy.merged_cells.ranges}
    for row in (1,2):
        a,b=sy.cell(row,32),sy.cell(row,3)
        assert copy(a.font)==copy(b.font) and copy(a.fill)==copy(b.fill)
        assert copy(a.alignment)==copy(b.alignment) and copy(a.protection)==copy(b.protection) and a.number_format==b.number_format
        for side in ('left','right','top','bottom','diagonal'):
            x,y=getattr(a.border,side),getattr(b.border,side)
            assert getattr(x,'style',None)==getattr(y,'style',None) and getattr(x,'color',None)==getattr(y,'color',None)
    assert sy.auto_filter.filterColumn[0].colId==31 and sy.auto_filter.filterColumn[0].filters.filter==['49']
    assert str(sy.data_validations.dataValidation[0].sqref)=='AF3:AF5'
    assert any(str(k.sqref)=='AF3:AF5' and rules[0].formula==['AF3>0'] for k,rules in sy.conditional_formatting._cf_rules.items())
    assert sy.freeze_panes=='B3' and after['STATS1'].freeze_panes=='B4'
    assert after['Unrelated']['A1'].value=="='STATS1'!F96+'SYMBOLS'!AF3"
    before.close();after.close()
    cached=load_workbook(out,data_only=True);assert cached['STATS1']['F96'].value==3;cached.close()
    with zipfile.ZipFile(path) as a,zipfile.ZipFile(out) as b:
        assert a.read('xl/styles.xml')==b.read('xl/styles.xml')
        assert all(a.read(n)==b.read(n) for n in a.namelist() if n not in result['changed_parts'])


def test_counter_trend_stats_positions_refresh_idempotent(tmp_path):
    path=tmp_path/'generation.xlsx';rows=_counter_position_fixture(path)
    # The normal generated layout has no Counter Trend metric before the
    # existing additive writer emits it at the edge. Its final wrapper positions it.
    wb=load_workbook(path);wb['STATS1'].delete_rows(137,2);wb['SYMBOLS'].delete_cols(49,2)
    for letter in ('AW','AX'):del wb['SYMBOLS'].column_dimensions[letter]
    wb.save(path);wb.close()
    out=tmp_path/'generated.xlsx'
    result=mjw.prepare_counter_trend_package(path,out,expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),rows=[dict(rows[0],counter_trend='Yes')])
    assert result['summary_positions']['inverse_audit_verified']
    wb=load_workbook(out);assert wb['STATS1']['A96'].value=='Counter Trend';assert wb['SYMBOLS']['AF1'].value=='Counter Trend'
    assert sum(wb['STATS1'].cell(r,1).value=='Counter Trend' for r in range(1,wb['STATS1'].max_row+1))==1
    assert sum(wb['SYMBOLS'].cell(r,c).value=='Counter Trend' for r in (1,2) for c in range(1,wb['SYMBOLS'].max_column+1))==1
    wb.close();frozen=out.read_bytes();mjw._refresh_counter_trend_package(out)
    assert out.read_bytes()==frozen


def test_counter_trend_additive_schema_roundtrip_preserves_workbook(tmp_path,monkeypatch):
    import hashlib,zipfile
    from copy import copy
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.worksheet.filters import FilterColumn, Filters, SortState
    path=tmp_path/'pre.xlsx';rows=_counter_trend_fixture(path)
    wb=load_workbook(path);ws=wb['Trade Log'];ws.auto_filter.filterColumn.append(FilterColumn(colId=41,filters=Filters(filter=['S1'])))
    ws.auto_filter.sortState=SortState(ref='AR4:AR9');ws.conditional_formatting.add('AR4:AR9',FormulaRule(formula=['AR4="S1"'],stopIfTrue=True))
    wb['STATS1']['B4']="='Trade Log'!$AR$4";wb.save(path);wb.close()
    # Representative existing formula caches must survive the package permutation.
    frozen=tmp_path/'frozen.xlsx'
    with zipfile.ZipFile(path) as z,zipfile.ZipFile(frozen,'w') as out:
        for info in z.infolist():
            data=z.read(info.filename)
            if info.filename=='xl/worksheets/sheet1.xml':data=re.sub(rb'(<f>1\+2</f>)<v(?:\s*/>|></v>)',rb'\1<v>3</v>',data)
            out.writestr(copy(info),data)
    with zipfile.ZipFile(frozen) as z:assert b'<f>1+2</f><v>3</v>' in z.read('xl/worksheets/sheet1.xml')
    path=frozen
    appended=tmp_path/'appended.xlsx'
    mjw._prepare_counter_trend_cells_package(path,appended,expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),rows=[dict(rows[0],counter_trend=' yes '),dict(rows[1],counter_trend='no')])
    candidate=tmp_path/'grouped.xlsx';result=mjw.prepare_counter_trend_package(appended,candidate,expected_sha256=hashlib.sha256(appended.read_bytes()).hexdigest())
    assert result['preservation_verified'] and result['relocation']['inverse_audit_verified']
    wb=load_workbook(candidate);ws=wb['Trade Log'];h=mjw._trade_log_header_map(ws);c=h['Counter Trend']
    assert h['Early Close']+1==c==h['Setup']-1
    assert [ws.cell(r,c).value for r in range(4,7)]==['Yes','No',None]
    assert ws.freeze_panes=='G4' and ws['BB4'].value=='=1+2' and ws['BB4'].comment.text=='keep' and ws['BB4'].hyperlink.target=='https://example.invalid/keep'
    assert ws.column_dimensions['BB'].width==27 and ws.column_dimensions['AY'].hidden==True
    assert wb['STATS1']['B4'].value=="='Trade Log'!$AS$4"
    assert ws.auto_filter.filterColumn[0].colId==42 and ws.auto_filter.filterColumn[0].filters.filter==['S1']
    assert ws.auto_filter.sortState.ref=='AS4:AS9'
    assert any(str(key.sqref)=='AS4:AS9' and rules[0].formula==['AS4="S1"'] for key,rules in ws.conditional_formatting._cf_rules.items())
    assert any(str(d.formula1)=='"Yes,No"' and d.allowBlank and all(r.min_col==r.max_col==c and r.min_row==4 and r.max_row==9 for r in d.sqref.ranges) for d in ws.data_validations.dataValidation)
    wb.close()
    with zipfile.ZipFile(candidate) as z:
        assert b'<f>1+2</f><v>3</v>' in z.read('xl/worksheets/sheet1.xml')
        names=ET.fromstring(z.read('xl/workbook.xml'))
        filtered=[n for n in names.iter() if n.tag.endswith('definedName') and n.get('name')=='_xlnm._FilterDatabase' and n.get('localSheetId')=='0']
        assert len(filtered)==1 and filtered[0].text=="'Trade Log'!$A$3:$AY$9"
    pre_grouped=tmp_path/'pre-grouped.xlsx';mjw.prepare_counter_trend_package(path,pre_grouped,expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    assert mjw.read_master_journal_source(pre_grouped)['items']
    source=mjw.read_master_journal_source(candidate);byid={r['id']:r for r in source['items']};assert byid['t1']['counter_trend']=='Yes' and byid['t2']['counter_trend']=='No' and byid['unknown']['counter_trend']==''
    again=tmp_path/'again.xlsx';mjw.prepare_counter_trend_package(candidate,again,expected_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest());assert again.read_bytes()==candidate.read_bytes()
    original=candidate.read_bytes()
    with pytest.raises(ValueError):mjw.prepare_counter_trend_package(candidate,tmp_path/'invalid.xlsx',expected_sha256=hashlib.sha256(original).hexdigest(),rows=[dict(rows[0],counter_trend='maybe')])
    assert candidate.read_bytes()==original
    monkeypatch.setattr(mjw,'assign_trade_numbers_and_create_folders',lambda *a,**kw:{})
    update=mjw.update_master_journal_workbook_incremental(candidate,[dict(rows[0],counter_trend='')])
    assert update['ok'];assert next(r for r in mjw.read_master_journal_source(candidate)['items'] if r['id']=='t1')['counter_trend']==''
    mjw._refresh_counter_trend_package(candidate)
    assert next(r for r in mjw.read_master_journal_source(candidate)['items'] if r['id']=='t2')['counter_trend']=='No'


def test_counter_trend_counts_existing_workbook_periods_and_exclusions(tmp_path):
    import hashlib
    path=tmp_path/'counts.xlsx';rows=_counter_trend_fixture(path);out=tmp_path/'out.xlsx'
    rows=[dict(r,counter_trend='Yes' if r['id']!='unknown' else '') for r in rows]
    result=mjw.prepare_counter_trend_package(path,out,expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),rows=rows)
    assert result['counts']=={'overall':2,'fx':1,'crypto':1}
    wb=load_workbook(out);assert [wb['STATS1'].cell(3,c).value for c in range(1,5)]==['Counter Trend',2,1,1];assert wb['STATS1']['B2'].value==3
    assert wb['YEARLY REPORT']['B3'].value==2 and wb['2026']['F3'].value==2
    sy=wb['SYMBOLS'];assert [sy.cell(r,4).value for r in range(mjw.INSTRUMENT_AVERAGES_DATA_START_ROW,mjw.INSTRUMENT_AVERAGES_DATA_START_ROW+3)]==[1,1,0]
    wb.close()


def test_saved_excel_custom_layout_final_package_and_formula_caches(tmp_path, monkeypatch):
    import tools.master_journal_workbook as journal
    import zipfile, hashlib, os
    from copy import copy
    from openpyxl.chart import BarChart, Reference
    from openpyxl.worksheet.cell_range import CellRange
    from openpyxl.worksheet.table import Table
    from openpyxl.worksheet.filters import FilterColumn, Filters
    from xml.etree import ElementTree as ET
    monkeypatch.setattr(journal, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(journal, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setattr(journal, 'assign_trade_numbers_and_create_folders', lambda *a, **k: {})
    path = tmp_path / 'Trading Journal.xlsx'; snapshot = sample_snapshot()
    snapshot['items'][0]['notes']='generated note'
    journal._counter_build(snapshot, path, publish_recommendation_assets=False)
    additive = tmp_path / 'counter.xlsx'
    journal._prepare_counter_trend_cells_package(path, additive, expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), rows=snapshot['items'])
    os.replace(additive, path)
    wb=load_workbook(path);sy=wb['SYMBOLS']
    sy.add_table(Table(displayName='GeneratedFixtureSymbols',ref=f'A3:{journal.get_column_letter(sy.max_column)}{sy.max_row}',headerRowCount=0))
    wb.save(path);wb.close();journal._saved_journal_seed(path)
    # Reproduce the first destructive writer on a canonical isolated shape.
    legacy=tmp_path/'legacy-probe.xlsx';legacy.write_bytes(path.read_bytes())
    canonical=load_workbook(legacy);probe=canonical['Trade Log'];previous=journal._trade_log_header_map(probe)
    body={r:{h:probe.cell(r,c).value for h,c in previous.items()} for r in range(4,probe.max_row+1)}
    body[4]['Net P/L']=777;body[4]['Notes']=None
    for m in list(probe.merged_cells.ranges):probe.unmerge_cells(str(m))
    if probe.max_column>len(journal.TRADE_LOG_HEADERS):probe.delete_cols(len(journal.TRADE_LOG_HEADERS)+1,probe.max_column-len(journal.TRADE_LOG_HEADERS))
    for r,values in enumerate(journal._trade_log_three_row_header_values_for(journal.TRADE_LOG_HEADERS),1):
        for c,value in enumerate(values,1):probe.cell(r,c).value=value
    for c,h in enumerate(journal.TRADE_LOG_HEADERS,1):
        letter=journal.get_column_letter(c);probe.merge_cells(f'{letter}{2 if h in journal.MOVE_TO_FIELD_MAP else 1}:{letter}3')
    for r,values in body.items():
        for c,h in enumerate(journal.TRADE_LOG_HEADERS,1):probe.cell(r,c).value=values.get(h)
    canonical.save(legacy);canonical.close()
    journal._counter_incremental(legacy,[dict(snapshot['items'][0],net_profit=99,notes='upstream replacement')])
    old=load_workbook(legacy);assert old['Trade Log'].cell(4,_header_col(old['Trade Log'],'Net P/L')).value==99;assert old['Trade Log'].cell(4,_header_col(old['Trade Log'],'Notes')).value=='upstream replacement';old.close()
    wb = load_workbook(path); ws = wb['Trade Log']
    merges = [CellRange(str(m)) for m in ws.merged_cells.ranges]
    for m in list(ws.merged_cells.ranges): ws.unmerge_cells(str(m))
    ws.insert_cols(7)
    for m in merges:
        if m.min_col >= 7: m.shift(col_shift=1)
        elif m.max_col >= 7: m.max_col += 1
        ws.merge_cells(str(m))
    ws['G1'] = 'Alex custom'; ws['G4'] = 'keep my note'
    row = _trade_log_row_by_id(ws, 't1'); removed = _trade_log_row_by_id(ws, 't2')
    ws.delete_rows(removed)
    ws.cell(row, _header_col(ws, 'Qty')).value = None
    ws.cell(row, _header_col(ws, 'Net P/L')).value = 777
    ws.cell(row, _header_col(ws, 'Notes')).value = None
    ws.cell(row, _header_col(ws, 'Commission')).font=Font(size=19,color='FF123456',underline='single')
    ws.cell(row, _header_col(ws, 'Commission')).fill=PatternFill(fill_type=None)
    ws.cell(row, _header_col(ws, 'Notes')).comment = Comment('saved comment', 'Alex')
    ws['G4'].hyperlink = 'https://example.invalid/keep'
    ws['G4'].font = Font(name='Arial', size=18, color='FF334455', italic=True, underline='double')
    ws.row_dimensions[25].height = 37; ws['G25'].fill = PatternFill('solid', fgColor='ABCDEF')
    ws['G8'] = 'custom row without an ID'; ws.column_dimensions['G'].width = 41
    saved_filter=ws.auto_filter.ref
    ws.auto_filter.filterColumn.append(FilterColumn(colId=0,filters=Filters(filter=['manual criteria'])))
    manual = wb.create_sheet('Alex notes'); manual['A1'] = '=1+2'; manual['A2'] = '=1-1'; manual['A3'] = '="text"'; manual['A4'] = '=2+2'
    manual['C1'] = 1; manual['C2'] = 2; chart=BarChart(); chart.add_data(Reference(manual,min_col=3,min_row=1,max_row=2)); manual.add_chart(chart,'E5')
    manual.merge_cells('D1:E2'); manual.freeze_panes='B3'; manual.sheet_view.showGridLines=False
    wb._sheets.remove(manual); wb._sheets.insert(0, manual); wb.active=0
    wb.save(path); wb.close()
    # Model Excel's exact cache types, including zero/string/absent caches.
    frozen = tmp_path / 'frozen.xlsx'
    with zipfile.ZipFile(path) as before, zipfile.ZipFile(frozen,'w') as out:
        part=journal._worksheet_ooxml_part_name(before,'Alex notes')
        tradepart=journal._worksheet_ooxml_part_name(before,'Trade Log')
        for info in before.infolist():
            payload=before.read(info.filename)
            if info.filename==tradepart:
                payload=payload.replace(b'<worksheet ',b'<worksheet xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:custom="urn:alex:fixture" mc:Ignorable="custom" ',1)
            if info.filename==part:
                root=ET.fromstring(payload); ns='{'+journal._SPREADSHEETML_NAMESPACE+'}'
                for cell in root.findall('.//'+ns+'c'):
                    if cell.get('r') not in {'A1','A2','A3','A4'}: continue
                    for v in cell.findall(ns+'v'): cell.remove(v)
                    if cell.get('r')=='A3': cell.set('t','str')
                    if cell.get('r')!='A4': ET.SubElement(cell,ns+'v').text={'A1':'3','A2':'0','A3':'text'}[cell.get('r')]
                payload=ET.tostring(root)
            out.writestr(copy(info),payload)
    os.replace(frozen,path); original=path.read_bytes()
    new=dict(snapshot['items'][0],id='t3',symbol='NEWUSDT',commission=2.0,counter_trend='Yes',trade_number='C0099')
    real_build=journal._counter_build
    def accepted_links(*a,**k):
        result=real_build(*a,**k)
        generated=Path(a[1]);book=load_workbook(generated);sheet=book['Trade Log'];hm=journal._trade_log_header_map(sheet)
        for r in range(4,sheet.max_row+1):
            if sheet.cell(r,hm['Row ID']).value=='t3':sheet.cell(r,hm[journal.TRADE_NUMBER_HEADER]).hyperlink='Trades/C0099/'
        book.save(generated);book.close();return result
    monkeypatch.setattr(journal,'_counter_build',accepted_links)
    changed=dict(snapshot['items'][0],commission=1.234)
    requested=dict(snapshot,items=[changed,snapshot['items'][1],new])
    calculations=[]
    def statistics(rows,balances):
        calculations.append(rows)
        assert {r['id'] for r in rows}=={'t1','t3'}
        assert next(r for r in rows if r['id']=='t1')['net_profit']==777
        return snapshot['stats']  # numeric engine is existing; verify exact inputs here
    result=journal.update_master_journal_workbook_data_only(path,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_statistics_builder=statistics)
    assert calculations
    assert result['ok'],result; assert path.read_bytes()==original
    candidate=Path(result['candidate_path'])
    with zipfile.ZipFile(path) as before,zipfile.ZipFile(candidate) as after:
        assert b'xmlns:custom="urn:alex:fixture"' in after.read(tradepart)
        for name in before.namelist():
            if name.startswith(('xl/charts/','xl/drawings/')) or name==part:
                assert before.read(name)==after.read(name),name
    os.replace(candidate,path)
    assert journal.verify_saved_journal_workbook(path,expected_snapshot=requested)['ok']
    wb=load_workbook(path);ws=wb['Trade Log']
    assert wb.sheetnames[0]=='Alex notes'; assert ws['G4'].value=='keep my note'; assert ws['G4'].font.sz==18
    assert ws['G4'].font.u=='double' and ws['G4'].hyperlink.target=='https://example.invalid/keep'
    assert ws.cell(row,_header_col(ws,'Qty')).value is None
    assert ws.cell(row,_header_col(ws,'Net P/L')).value==777
    assert ws.cell(row,_header_col(ws,'Commission')).value==pytest.approx(1.234)
    assert ws.cell(row,_header_col(ws,'Commission')).font.sz==19
    assert ws.cell(row,_header_col(ws,'Commission')).font.u=='single'
    assert ws.cell(row,_header_col(ws,'Commission')).fill.patternType is None
    assert ws.cell(row,_header_col(ws,'Notes')).value is None
    ids=[ws.cell(r,_header_col(ws,'Row ID')).value for r in range(4,ws.max_row+1)]
    assert 't2' not in ids and ids.count('t3')==1
    assert _trade_log_row_by_id(ws,'t3')>25 and ws['G8'].value=='custom row without an ID'
    new_row=_trade_log_row_by_id(ws,'t3')
    assert ws.cell(new_row,_header_col(ws,journal.TRADE_NUMBER_HEADER)).hyperlink.target=='Trades/C0099/'
    assert ws.auto_filter.ref==saved_filter and ws.auto_filter.filterColumn[0].filters.filter==['manual criteria']
    sy=wb['SYMBOLS'];assert journal.range_boundaries(sy.tables['GeneratedFixtureSymbols'].ref)[3]==sy.max_row
    assert ws['G25'].fill.fgColor.rgb.endswith('ABCDEF') and ws.row_dimensions[25].height==37
    wb.close()
    cached=load_workbook(path,data_only=True);assert [cached['Alex notes'][f'A{i}'].value for i in range(1,5)]==[3,0,'text',None];cached.close()
    repeat=journal.update_master_journal_workbook_data_only(path,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_statistics_builder=statistics)
    os.replace(repeat['candidate_path'],path)
    wb=load_workbook(path);assert _trade_log_row_by_id(wb['Trade Log'],'t3')>25
    assert 't2' not in [wb['Trade Log'].cell(r,_header_col(wb['Trade Log'],'Row ID')).value for r in range(4,wb['Trade Log'].max_row+1)];wb.close()
    # Predating the ownership feature: even equality on the first refresh is
    # not proof of generator ownership of a saved manual value or clear.
    legacy_saved=tmp_path/'legacy-saved.xlsx';book=load_workbook(path)
    for name in list(book.defined_names):
        if name.startswith(journal._SAVED_JOURNAL_PREFIX):del book.defined_names[name]
    book.save(legacy_saved);book.close()
    legacy_request=dict(snapshot,items=[dict(changed,net_profit=777,notes=None),new])
    first=journal.update_master_journal_workbook_data_only(legacy_saved,legacy_request,preserve_existing_layout=True,publish_recommendation_assets=False)
    os.replace(first['candidate_path'],legacy_saved)
    revised=dict(changed,net_profit=99,notes='broker replacement')
    imported=journal.update_master_journal_workbook_incremental(legacy_saved,[revised])
    assert imported['ok'] and imported['diagnostics']['saved_edits']['protected']
    book=load_workbook(legacy_saved);sheet=book['Trade Log'];r=_trade_log_row_by_id(sheet,'t1')
    assert sheet.cell(r,_header_col(sheet,'Net P/L')).value==777
    assert sheet.cell(r,_header_col(sheet,'Notes')).value is None;book.close()


def test_saved_journal_ownership_defined_name_literals_are_excel_safe(tmp_path):
    import xml.etree.ElementTree as ET,base64,zlib,json
    import tools.master_journal_workbook as journal
    from openpyxl import Workbook,load_workbook
    from io import BytesIO
    from zipfile import ZipFile
    book=Workbook();book.active['A1']='authored';source=tmp_path/'metadata.xlsx';book.save(source);book.close()
    record={'schema':1,'cells':{'saved-clear':None},'seen_ids':['trade-one'],'protected':{str(i):str(i*i)+'value'+str(i*19) for i in range(9000)}}
    with ZipFile(source) as package:raw=package.read('xl/workbook.xml')
    changed=journal._saved_journal_names(raw,record)
    ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    names=[n for n in ET.fromstring(changed).find(ns+'definedNames') if n.get('name','').startswith(journal._SAVED_JOURNAL_PREFIX)]
    assert len(names)>1 and all(n.text.startswith('"') and n.text.endswith('"') and len(n.text)<=252 for n in names)
    parsed=Workbook()
    from openpyxl.workbook.defined_name import DefinedName
    for n in names:parsed.defined_names.add(DefinedName(n.get('name'),attr_text=n.text))
    assert journal._saved_journal_ownership(parsed)==record
    # Existing pre-fix chunks remain readable for exact private recovery.
    encoded=base64.b64encode(zlib.compress(json.dumps(record,separators=(',',':')).encode())).decode()
    legacy=Workbook()
    for i,start in enumerate(range(0,len(encoded),2000)):legacy.defined_names.add(DefinedName(journal._SAVED_JOURNAL_PREFIX+f'{i:05d}',attr_text='"'+encoded[start:start+2000]+'"'))
    assert journal._saved_journal_ownership(legacy)==record
    parsed.close();legacy.close()


def _simulation_cache_fixture(path, existing=False):
    import zipfile
    from xml.etree import ElementTree as ET
    from openpyxl import Workbook, load_workbook
    wb = load_workbook(path) if existing else Workbook()
    if not existing:
        wb.active.title = 'Inputs'
        for row in range(1, 101): wb['Inputs'].cell(row, 1, row)
    ws = wb.create_sheet(' SIM')
    ws['A1'] = '=RAND()'
    for row in range(2, 107): ws.cell(row, 1, f'=A{row-1}+1')
    ws['B1'] = '=COUNTIF(A1:A106,">0")'
    ws['C1'] = '=STDEV(A1:A106)'
    ws['L1'] = '=AVERAGE(A1:A106)'
    ws['E1'] = '=A1+1'; ws['E2'] = '=A2+1'
    if not existing:
        ws['F1'] = '=Inputs!A1'
        for row in range(2, 107): ws.cell(row, 6, f'=F{row-1}+1')
    wb.save(path); wb.close()
    with zipfile.ZipFile(path) as z:
        parts = {i.filename: (i,z.read(i.filename)) for i in z.infolist()}
        import tools.master_journal_workbook as j
        part = j._worksheet_ooxml_part_name(z, ' SIM')
    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    root = ET.fromstring(parts[part][1])
    for c in root.findall('.//'+ns+'c'):
        f=c.find(ns+'f')
        if f is None: continue
        v=c.find(ns+'v')
        if v is None:v=ET.SubElement(c,ns+'v')
        v.text='0.5'
        if c.get('r')=='E1':f.attrib.update(t='shared',si='0',ref='E1:E2')
        if c.get('r')=='E2':f.attrib.update(t='shared',si='0');f.text=None
    parts[part]=(parts[part][0],ET.tostring(root))
    with zipfile.ZipFile(path,'w') as z:
        for info,data in parts.values():z.writestr(info,data)
    return part,parts[part][1]


def test_saved_journal_patch_preserves_simulation_caches(tmp_path, monkeypatch):
    import tools.master_journal_workbook as j
    import zipfile, subprocess
    from io import BytesIO
    from openpyxl import load_workbook, Workbook
    from xml.etree import ElementTree as ET
    path=tmp_path/'synthetic.xlsx';part,sim=_simulation_cache_fixture(path)
    original=path.read_bytes();wb=load_workbook(path)
    wanted=Workbook().active;wanted['A2']=222
    with zipfile.ZipFile(path) as z:input_xml=z.read(j._worksheet_ooxml_part_name(z,'Inputs'))
    real=j.ET.fromstring;calls=[]
    def counted(data,*a,**k):
        if data==input_xml:calls.append(1)
        return real(data,*a,**k)
    monkeypatch.setattr(j.ET,'fromstring',counted)
    out=tmp_path/'out.xlsx'
    j._saved_journal_patch(original,out,wb,{'Inputs':{'A2':(wanted['A2'],wb['Inputs']['A2'])}}, {})
    assert len(calls)<10, 'original-row membership reparses the worksheet per row'
    with zipfile.ZipFile(out) as z:assert z.read(part)==sim
    wanted['A1']=999
    j._saved_journal_patch(original,out,wb,{'Inputs':{'A1':(wanted['A1'],wb['Inputs']['A1'])}}, {})
    ns='{'+j._SPREADSHEETML_NAMESPACE+'}'
    with zipfile.ZipFile(out) as z:
        root=real(z.read(part));cells={c.get('r'):c for c in root.findall('.//'+ns+'c')}
        assert cells['F106'].find(ns+'v') is None
        assert cells['A1'].find(ns+'v').text=='0.5'
        assert cells['E2'].find(ns+'f').attrib=={'t':'shared','si':'0'}
    for formula in ['=INDIRECT("A1")','=Z1']:
        wb[' SIM']['Z1']=formula
        # Give the unsupported/cyclic formula a saved cache in original XML.
        with zipfile.ZipFile(BytesIO(original)) as z:parts={i.filename:(i,z.read(i.filename)) for i in z.infolist()}
        root=real(parts[part][1]);row=root.find(ns+'sheetData/'+ns+'row');c=ET.SubElement(row,ns+'c',r='Z1');ET.SubElement(c,ns+'f').text=formula[1:];ET.SubElement(c,ns+'v').text='1'
        parts[part]=(parts[part][0],ET.tostring(root));buf=BytesIO()
        with zipfile.ZipFile(buf,'w') as z:
            for info,data in parts.values():z.writestr(info,data)
        with pytest.raises(ValueError,match='Cannot prove cached'):
            j._saved_journal_patch(buf.getvalue(),tmp_path/'refused.xlsx',wb,{'Inputs':{'A1':(wanted['A1'],wb['Inputs']['A1'])}}, {})
        assert path.read_bytes()==original
    wb.close()
    # Exactly one pinned, read-only compatibility inspection; no live workbook.
    pinned=subprocess.run(['git','cat-file','blob','8c60557a499da66cf38526173ba74096024c1c88'],capture_output=True,check=True).stdout
    fixture=tmp_path/'pinned.xlsx';fixture.write_bytes(pinned);loaded=load_workbook(fixture)
    cache={};count=0
    with zipfile.ZipFile(fixture) as z:
        root=real(z.read(j._worksheet_ooxml_part_name(z,' SIM')))
        for c in root.findall('.//'+ns+'c'):
            if c.find(ns+'f') is not None and c.find(ns+'v') is not None and c.find(ns+'v').text is not None:
                result=j._saved_journal_dependencies(loaded,' SIM',loaded[' SIM'][c.get('r')].value,cache=cache)
                assert result['safe'],(c.get('r'),result)
                count+=1
    assert count==511
    loaded.close()


def test_saved_journal_append_uses_original_style_indices(tmp_path, monkeypatch):
    import subprocess, zipfile, time
    from xml.etree import ElementTree as ET
    import tools.master_journal_workbook as journal
    started=time.monotonic()
    def phase(name):print('saved_style_phase',name,round(time.monotonic()-started,3),flush=True)
    phase('extract pinned input')
    original=subprocess.run(['git','cat-file','blob','8c60557a499da66cf38526173ba74096024c1c88'],capture_output=True,check=True).stdout
    path=tmp_path/'Trading Journal.xlsx';path.write_bytes(original)
    monkeypatch.setattr(journal,'REPORT_START_YEAR',2026)
    monkeypatch.setattr(journal,'REPORT_MIN_END_YEAR',2026)
    ns='{'+journal._SPREADSHEETML_NAMESPACE+'}'
    def package(path):
        with zipfile.ZipFile(path) as z:return {n:z.read(n) for n in z.namelist()}
    before=package(path)
    with zipfile.ZipFile(path) as z:
        trade=journal._worksheet_ooxml_part_name(z,journal.TRADE_LOG_SHEET)
        symbols=journal._worksheet_ooxml_part_name(z,journal.SYMBOLS_SHEET)
        sim=journal._worksheet_ooxml_part_name(z,' SIM')
    def row_ids(parts):
        strings=[]
        if 'xl/sharedStrings.xml' in parts:
            strings=[''.join(x.itertext()) for x in ET.fromstring(parts['xl/sharedStrings.xml'])]
        def text(c):
            if c.get('t')=='inlineStr':return ''.join(t.text or '' for t in c.findall('.//'+ns+'t'))
            v=c.find(ns+'v');value=v.text if v is not None else ''
            return strings[int(value)] if c.get('t')=='s' and value else value
        cells=ET.fromstring(parts[trade]).findall('.//'+ns+'c')
        column=next(coordinate_to_tuple(c.get('r'))[1] for c in cells if text(c)=='Row ID')
        return [text(c) for c in cells if coordinate_to_tuple(c.get('r'))[1]==column and coordinate_to_tuple(c.get('r'))[0]>=4 and text(c)]
    prior=row_ids(before);assert len(prior)==1573
    new_id='bybit:demo:trade:REPROCHECKUSDT:saved-style-regression'
    row=dict(id=new_id,row_type='trade',source='bybit',account='Bybit Demo',account_label='Bybit Demo',symbol='REPROCHECKUSDT',side='Buy',qty=1,entry_price=100,exit_price=110,net_profit=10,commission=0,r_multiple=2,currency='USDT',result_currency='USDT',open_time='2026-11-13T00:00:00Z',close_time='2026-11-13T01:00:00Z',test='No')
    snapshot=dict(items=[row],balances=[],stats={'totals':{},'groups':{}})
    phase('real saved-package writer start')
    result=journal.update_master_journal_workbook_data_only(path,snapshot,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids={new_id})
    phase('real saved-package writer returned')
    assert result['ok'],result
    candidate=Path(result['candidate_path'])
    assert candidate!=path and path.read_bytes()==original
    checked=journal.verify_saved_journal_workbook(candidate,expected_snapshot=snapshot)
    phase('real saved-package verifier returned')
    assert checked and checked['ok'],checked
    after=package(candidate);ids=row_ids(after)
    assert ids.count(new_id)==1 and set(prior).issubset(ids)
    # New row formats may append definitions; every saved definition/index stays.
    oldstyles=ET.fromstring(before['xl/styles.xml']);newstyles=ET.fromstring(after['xl/styles.xml'])
    for group in oldstyles:
        actual=newstyles.find(group.tag)
        assert all(ET.tostring(a)==ET.tostring(b) for a,b in zip(group,actual))
    assert after[sim]==before[sim]
    oldsymbols={c.get('r'):c for c in ET.fromstring(before[symbols]).findall('.//'+ns+'c')}
    newsymbols={c.get('r'):c for c in ET.fromstring(after[symbols]).findall('.//'+ns+'c')}
    assert oldsymbols['AG128'].get('s','0')=='313'
    assert newsymbols['AG129'].get('s','0')=='313'
    for name,raw in before.items():
        if not name.startswith('xl/worksheets/sheet') or not name.endswith('.xml'):continue
        old=ET.fromstring(raw);new=ET.fromstring(after[name]);cells={c.get('r'):c for c in new.findall('.//'+ns+'c')}
        row_map={}
        if name==trade:
            books=[load_workbook(path),load_workbook(candidate)]
            maps=[journal._saved_journal_map(book)[1]['Trade Log'] for book in books]
            row_map={row:maps[1][identity] for identity,row in maps[0].items()}
            for book in books:book.close()
        for cell in old.findall('.//'+ns+'c'):
            row,col=coordinate_to_tuple(cell.get('r'));coord=get_column_letter(col)+str(row_map.get(row,row))
            assert coord in cells
            assert cell.get('s','0')==cells[coord].get('s','0'),(name,cell.get('r'))
        for field in ['cols','sheetViews','mergeCells','sheetFormatPr','pageMargins','pageSetup','drawing','legacyDrawing']:
            left=old.find(ns+field);right=new.find(ns+field)
            assert (ET.tostring(left) if left is not None else None)==(ET.tostring(right) if right is not None else None),(name,field)
    assert path.read_bytes()==original
    phase('all preservation assertions completed; 1573 prior IDs retained; AG129=313')


def test_saved_journal_trade_log_filter_covers_owned_tail(tmp_path, monkeypatch):
    import subprocess, zipfile, json, hashlib
    from copy import deepcopy
    from xml.etree import ElementTree as ET
    import tools.master_journal_workbook as j
    ns='{'+j._SPREADSHEETML_NAMESPACE+'}'
    def parts(path):
        with zipfile.ZipFile(path) as z:return {n:z.read(n) for n in z.namelist()}
    def filter_names(raw, book, ref):
        return [n for n in ET.fromstring(raw).findall(ns+'definedNames/'+ns+'definedName') if j._saved_journal_filter_name_matches(n,'Trade Log',book.sheetnames.index('Trade Log'),ref)]
    original=subprocess.run(['git','cat-file','blob','a0b47cf2ceb79f7f2a7f0b786a56048b6f2a6fa8'],capture_output=True,check=True).stdout
    historical=subprocess.run(['git','cat-file','blob','8c60557a499da66cf38526173ba74096024c1c88'],capture_output=True,check=True).stdout
    path=tmp_path/'pinned.xlsx';path.write_bytes(original)
    history=tmp_path/'historical.xlsx';history.write_bytes(historical)
    wb=load_workbook(path);oldbook=load_workbook(history)
    before=parts(path);record=j._saved_journal_ownership(wb);original_record=deepcopy(record)
    _,row_index,headers,_=j._saved_journal_map(wb)
    _,old_index,_,_=j._saved_journal_map(oldbook)
    assert len(row_index['Trade Log'])==1581
    assert wb['Trade Log'].auto_filter.ref==oldbook['Trade Log'].auto_filter.ref=='A3:AY1576'
    old_ids=[identity for identity,row in sorted(old_index['Trade Log'].items(),key=lambda item:item[1])]
    prefix=[identity for identity,row in sorted(row_index['Trade Log'].items(),key=lambda item:item[1]) if row<=1576]
    assert len(prefix)==1573 and prefix==old_ids
    assert hashlib.sha256(json.dumps(prefix,separators=(',',':')).encode()).hexdigest()=='10cb837a451f4e8ec83552ebab8a645e080b12d0ff572fc25ad556841839f1c4'
    oldbook.close()
    with zipfile.ZipFile(path) as z:
        trade=j._worksheet_ooxml_part_name(z,'Trade Log');sim=j._worksheet_ooxml_part_name(z,' SIM')
    assert len(filter_names(before['xl/workbook.xml'],wb,'A3:AY1576'))==1
    elsa=next(identity for identity in row_index['Trade Log'] if ':ELSAUSDT:' in identity and row_index['Trade Log'][identity]==1577)
    c385=wb['Trade Log']['A1577'];assert c385.value=='C385' and c385.hyperlink
    saved_link=deepcopy(c385.hyperlink)
    # Every uncovered ID must be proven; one missing ownership entry blocks adoption.
    unproven=deepcopy(record);unproven['cells'].pop(json.dumps(['Trade Log',elsa,'Row ID']))
    assert j._saved_journal_trade_filter_plan(wb,{},unproven,before['xl/workbook.xml']) is None
    saved_id=wb['Trade Log']['AY4'].value;wb['Trade Log']['AY4']='authored-identity'
    assert j._saved_journal_trade_filter_plan(wb,{},record,before['xl/workbook.xml']) is None
    wb['Trade Log']['AY4']=saved_id
    candidate=tmp_path/'Trade Log filter acceptance.xlsx'
    changed=j._saved_journal_patch(original,candidate,wb,{},record)
    assert changed==[], 'range-only repair must not report changed trade cells'
    after=parts(candidate)
    assert path.read_bytes()==original
    for name,raw in before.items():
        if name not in (trade,'xl/workbook.xml'):assert after[name]==raw,name
    assert after['xl/styles.xml']==before['xl/styles.xml'] and after[sim]==before[sim]
    caches=[c for c in ET.fromstring(after[sim]).findall('.//'+ns+'c') if c.find(ns+'f') is not None and c.find(ns+'v') is not None and c.find(ns+'v').text is not None]
    assert len(caches)==511
    repaired=ET.fromstring(after[trade]);assert repaired.find(ns+'autoFilter').get('ref')=='A3:AY1584'
    repaired.find(ns+'autoFilter').set('ref','A3:AY1576')
    assert j._journal_xml_signature(repaired)==j._journal_xml_signature(ET.fromstring(before[trade]))
    assert len(filter_names(after['xl/workbook.xml'],wb,'A3:AY1584'))==1
    # Inverse-audit all workbook metadata except legitimate ownership and the exact name range.
    docs=[ET.fromstring(before['xl/workbook.xml']),ET.fromstring(after['xl/workbook.xml'])]
    for doc in docs:
        names=doc.find(ns+'definedNames')
        for n in list(names):
            if n.get('name','').startswith(j._SAVED_JOURNAL_PREFIX):names.remove(n)
            elif j._saved_journal_filter_name_matches(n,'Trade Log',wb.sheetnames.index('Trade Log'),'A3:AY1584'):n.text=n.text.replace('1584','1576')
    assert j._journal_xml_signature(docs[0])==j._journal_xml_signature(docs[1])
    for mode in (False,True):
        reopened=load_workbook(candidate,data_only=mode)
        assert reopened['Trade Log'].auto_filter.ref=='A3:AY1584'
        assert reopened['Trade Log']['A1577'].value=='C385'
        assert reopened['Trade Log']['A1577'].hyperlink==saved_link
        if not mode:
            _,actual,_,_=j._saved_journal_map(reopened);assert actual['Trade Log']==row_index['Trade Log']
            owned=j._saved_journal_ownership(reopened)
            assert owned['ranges']['Trade Log']['filter']=='A3:AY1584'
            owned.pop('ranges');previous=deepcopy(original_record);previous.pop('ranges');assert owned==previous
        reopened.close()
    wb.close()
    monkeypatch.setattr(j,'REPORT_START_YEAR',2026);monkeypatch.setattr(j,'REPORT_MIN_END_YEAR',2026)
    monkeypatch.setattr(j,'assign_trade_numbers_and_create_folders',lambda *a,**k:{})
    small=tmp_path/'small.xlsx';snapshot=sample_snapshot();j._counter_build(snapshot,small,publish_recommendation_assets=False)
    book=load_workbook(small);ws=book['Trade Log']
    # This filter test needs an unambiguous grid donor. The two-row template
    # otherwise contains only two different perimeter border variants.
    for left,right in zip(ws[4],ws[5]):
        right._style=copy(left._style)
    ws.auto_filter.add_filter_column(3,['Bybit Demo'])
    ws.auto_filter.add_sort_condition('B4:B4')
    book.save(small);book.close();j._saved_journal_seed(small)
    raw=parts(small)
    with zipfile.ZipFile(small) as z:smallpart=j._worksheet_ooxml_part_name(z,'Trade Log')
    old_filter=ET.fromstring(raw[smallpart]).find(ns+'autoFilter');ref=old_filter.get('ref');end=range_boundaries(ref)[3]
    row=dict(snapshot['items'][0]);row.update(id='bybit:demo:trade:FILTERCHECKUSDT:new',symbol='FILTERCHECKUSDT',account='Bybit Demo',account_label='Bybit Demo',qty=1,entry_price=100,exit_price=110,net_profit=10,commission=0,currency='USDT')
    requested=dict(items=[row],balances=[],stats={'totals':{},'groups':{}})
    result=j.update_master_journal_workbook_data_only(small,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids={row['id']})
    assert result['ok'];new=Path(result['candidate_path']);assert j.verify_saved_journal_workbook(new,expected_snapshot=requested)['ok']
    appended=parts(new);new_filter=ET.fromstring(appended[smallpart]).find(ns+'autoFilter');assert new_filter.get('ref')==ref.rsplit(':',1)[0]+':AY'+str(end+1)
    check=deepcopy(new_filter);check.set('ref',ref);assert j._journal_xml_signature(check)==j._journal_xml_signature(old_filter)
    view=load_workbook(new);assert len(filter_names(appended['xl/workbook.xml'],view,new_filter.get('ref')))==1;view.close()
    # An authored narrowing and a deletion must survive the normal saved writer.
    for label,authored in [('narrow','A3:AY3'),('deleted',None)]:
        custom=tmp_path/(label+'.xlsx');custom.write_bytes(small.read_bytes());book=load_workbook(custom);book['Trade Log'].auto_filter.ref=authored;book.save(custom);book.close()
        result=j.update_master_journal_workbook_data_only(custom,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids={row['id']})
        assert result['ok'];view=load_workbook(result['candidate_path']);assert view['Trade Log'].auto_filter.ref==authored;view.close()
    print('FILTER_ACCEPTANCE '+json.dumps(dict(candidate=str(candidate),sha256=hashlib.sha256(candidate.read_bytes()).hexdigest(),ids=1581,caches=511,filter='A3:AY1584',C385='preserved')),flush=True)


def test_saved_journal_legacy_trade_order_and_formats(tmp_path, monkeypatch):
    import subprocess, zipfile, hashlib, json, time
    import tools.master_journal_workbook as j
    from xml.etree import ElementTree as ET
    from copy import deepcopy
    ns='{'+j._SPREADSHEETML_NAMESPACE+'}'
    started=time.monotonic()
    def phase(message):print('trade_layout_phase',message,round(time.monotonic()-started,3),flush=True)
    def parts(path):
        with zipfile.ZipFile(path) as z:return {n:z.read(n) for n in z.namelist()}
    original=subprocess.run(['git','cat-file','blob','a0b47cf2ceb79f7f2a7f0b786a56048b6f2a6fa8'],capture_output=True,check=True).stdout
    historical=subprocess.run(['git','cat-file','blob','8c60557a499da66cf38526173ba74096024c1c88'],capture_output=True,check=True).stdout
    path=tmp_path/'pinned.xlsx';path.write_bytes(original)
    history=tmp_path/'historical.xlsx';history.write_bytes(historical)
    before=parts(path);book=load_workbook(path);old=load_workbook(history)
    ws=book['Trade Log'];headers=j._trade_log_header_map(ws);indices=j._saved_journal_map(book)[1]['Trade Log']
    oldids=j._saved_journal_map(old)[1]['Trade Log'];tail=set(indices)-set(oldids);assert len(tail)==8 and len(indices)==1581
    donor=old['Trade Log'].max_row
    signature=[old['Trade Log'].cell(donor,c).style_id for c in range(1,52)]
    for identity in tail:assert [ws.cell(indices[identity],c).style_id for c in range(1,52)]==signature
    from collections import Counter
    saved_trade=old['Trade Log'];saved_headers=j._trade_log_header_map(saved_trade)
    ordinary=[row for row in oldids.values() if str(saved_trade.cell(row,saved_headers['Row Type']).value or '').lower()=='trade']
    baseline_borders=[copy(old._borders[Counter(saved_trade.cell(row,c)._style.borderId for row in ordinary).most_common(1)[0][0]]) for c in range(1,52)]
    plain=[row for row in ordinary if not saved_trade.cell(row,1).hyperlink]
    base_font=copy(old._fonts[Counter(saved_trade.cell(row,1)._style.fontId for row in plain).most_common(1)[0][0]])
    linked_font=j._trade_number_link_font(base_font)
    values={identity:[ws.cell(row,c).value for c in range(1,52)] for identity,row in indices.items()}
    with zipfile.ZipFile(path) as z:
        trade_part=j._worksheet_ooxml_part_name(z,'Trade Log')
    def saved_styles(payload):
        return {int(row.get('r')):{coordinate_to_tuple(c.get('r'))[1]:c.get('s','0') for c in row}
            for row in ET.fromstring(payload).find(ns+'sheetData')}
    original_styles=saved_styles(before[trade_part])
    source_cells={c.get('r'):c for c in ET.fromstring(before[trade_part]).findall('.//'+ns+'c')}
    elsa=next(i for i in tail if values[i][0]=='C385')
    original_entry=source_cells[get_column_letter(headers['Entry Price'])+str(indices[elsa])].find(ns+'v').text.encode('ascii')
    styles={identity:[original_styles[row].get(c,'0') for c in range(1,52)] for identity,row in indices.items()}
    links={identity:deepcopy(ws.cell(row,1).hyperlink) for identity,row in indices.items()}
    row_settings={identity:dict(ws.row_dimensions[row]) for identity,row in indices.items()}
    def stamp(identity):
        row=indices[identity]
        field='Open Time' if ws.cell(row,headers['Row Type']).value=='trade' else 'Close Time'
        value=ws.cell(row,headers[field]).value
        return value if value is not None else datetime.min
    ordered=sorted(sorted(indices,key=indices.get),key=stamp,reverse=True)
    positions={identity:row for row,identity in enumerate(ordered,4)}
    position_by_old={r:positions[identity] for identity,r in indices.items()}
    original_validation=[[str(ref) for ref in item.sqref.ranges] for item in ws.data_validations.dataValidation]
    old.close();book.close()
    monkeypatch.setattr(j,'REPORT_START_YEAR',2026);monkeypatch.setattr(j,'REPORT_MIN_END_YEAR',2026)
    empty=dict(items=[],balances=[],stats={'totals':{},'groups':{}})
    phase('normal writer legacy repair')
    result=j.update_master_journal_workbook_data_only(path,empty,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids=set())
    assert result['ok'],result
    candidate=Path(result['candidate_path']);assert j.verify_saved_journal_workbook(candidate)['ok']
    after=parts(candidate)
    candidate_styles=saved_styles(after[trade_part])
    with zipfile.ZipFile(path) as z:
        part=j._worksheet_ooxml_part_name(z,'Trade Log');sim=j._worksheet_ooxml_part_name(z,' SIM')
        calendar_part=j._worksheet_ooxml_part_name(z,'P&L Calendar')
    for name,raw in before.items():
        if name not in (part,'xl/styles.xml','xl/workbook.xml',calendar_part):assert after[name]==raw,name
    # The historical blob pre-dates opening-month attribution. Allow only the
    # generated Calendar summaries to refresh, with all presentation retained.
    historical_book=load_workbook(path)
    final_book=load_workbook(candidate)
    try:
        old_months=j._pnl_calendar_month_cells(historical_book['P&L Calendar'])
        final_months=j._pnl_calendar_month_cells(final_book['P&L Calendar'])
        assert final_months.keys()==old_months.keys()
        grouped=j._pnl_calendar_projection(historical_book,headers,indices.values(),path)
        a,b=(ET.fromstring(parts[calendar_part]) for parts in (before,after))
        old_cells={cell.get('r'):cell for cell in a.findall('.//'+ns+'c')}
        final_cells={cell.get('r'):cell for cell in b.findall('.//'+ns+'c')}
        for month, saved in old_months.items():
            if not j._pnl_calendar_is_summary(saved):
                continue
            shown=final_months[month]
            assert (shown.value or None)==j._pnl_calendar_expected_text(grouped.get(month))
            if saved.value!=shown.value:
                left=old_cells[saved.coordinate]
                right=final_cells[shown.coordinate]
                right.attrib.pop('t',None)
                if left.get('t'):right.set('t',left.get('t'))
                right[:]=[n for n in right if n.tag not in {ns+'v',ns+'is'}]
                right.extend(deepcopy(n) for n in left if n.tag in {ns+'v',ns+'is'})
        assert j._journal_xml_signature(a)==j._journal_xml_signature(b)
    finally:
        final_book.close();historical_book.close()
    assert after[sim]==before[sim]
    assert sum(c.find(ns+'f') is not None and c.find(ns+'v') is not None and c.find(ns+'v').text is not None for c in ET.fromstring(after[sim]).findall('.//'+ns+'c'))==511
    for group in ET.fromstring(before['xl/styles.xml']):
        new=ET.fromstring(after['xl/styles.xml']).find(group.tag)
        assert len(new)>=len(group)
        assert all(j._journal_xml_signature(a)==j._journal_xml_signature(b) for a,b in zip(group,new))
    for mode in (False,True):
        check=load_workbook(candidate,data_only=mode);sheet=check['Trade Log'];actual=j._saved_journal_map(check)[1]['Trade Log']
        assert set(actual)==set(indices) and len(actual)==1581
        assert actual==positions
        assert sheet.cell(actual[elsa],1).value=='C385'
        assert sheet.cell(actual[elsa],headers['Entry Price']).number_format=='0.00000'
        assert sheet.auto_filter.ref=='A3:AY1584'
        assert sheet.cell(actual[elsa],1).fill.fgColor.rgb[-6:]==j.LOSS_FILL
        ake=next(i for i in tail if values[i][0]=='C388')
        assert sheet.cell(actual[ake],1).fill.fgColor.rgb[-6:]==j.PROFIT_FILL
        for identity,row in actual.items():
            assert [sheet.cell(row,c).value for c in range(1,52)]==values[identity]
            if identity not in tail:assert [candidate_styles[row].get(c,'0') for c in range(1,52)]==styles[identity]
            link=sheet.cell(row,1).hyperlink
            if links[identity]:
                assert link.target==links[identity].target and link.location==links[identity].location and link.ref=='A'+str(row)
            if identity in tail:
                for col in range(1,52):
                    cell=sheet.cell(row,col)
                    assert cell.border==baseline_borders[col-1],(identity,col,'complete saved border')
                    if cell.value not in (None,''):assert cell.alignment.horizontal=='left',(identity,col)
                if links[identity]:assert copy(sheet.cell(row,1).font)==linked_font
                else:assert copy(sheet.cell(row,1).font)==base_font
            assert dict(sheet.row_dimensions[row])==row_settings[identity]
        opened=[sheet.cell(r,headers['Open Time']).value for r in sorted(actual.values())
                if sheet.cell(r,headers['Row Type']).value=='trade']
        assert opened==sorted(opened,reverse=True)
        cf=sheet.conditional_formatting._cf_rules
        new_anchor=position_by_old[4]
        assert any(str(k.sqref)==f'B{new_anchor}:AO{new_anchor} AQ{new_anchor}:AY{new_anchor}'
                   and any(r.priority==3 for r in rules) for k,rules in cf.items())
        assert any(str(k.sqref)=='A4:AY1584' for k in cf)
        def validation_members(refs, remap):
            members=set()
            for ref in refs:
                left,top,right,bottom=range_boundaries(ref)
                members.update((col,remap.get(row,row)) for col in range(left,right+1) for row in range(top,bottom+1))
            return members
        actual_validations=sheet.data_validations.dataValidation
        assert len(actual_validations)==len(original_validation)
        for rule, initial in zip(actual_validations, original_validation):
            assert validation_members([str(ref) for ref in rule.sqref.ranges],{})==validation_members(initial,position_by_old)
        assert {values[i][0] for i in tail if links[i]}=={'C389','C388','C386','C385'}
        check.close()
    after_cells={c.get('r'):c for c in ET.fromstring(after[part]).findall('.//'+ns+'c')}
    assert after_cells[get_column_letter(headers['Entry Price'])+str(positions[elsa])].find(ns+'v').text.encode('ascii')==original_entry
    phase('repeat normal writer for idempotence')
    repeat=j.update_master_journal_workbook_data_only(candidate,empty,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids=set())
    assert repeat['ok'],repeat
    repeated=parts(Path(repeat['candidate_path']))
    for name in [part,'xl/styles.xml',sim]:assert repeated[name]==after[name],name
    assert path.read_bytes()==original
    phase('complete')
    print('ORDER_FORMAT_ACCEPTANCE '+json.dumps(dict(candidate=str(candidate),sha256=hashlib.sha256(candidate.read_bytes()).hexdigest(),ids=1581,caches=511,order='Open Time',C385=f'row {positions[elsa]} red',C388='green')),flush=True)


def test_saved_journal_future_trade_order_and_authored_layout(tmp_path, monkeypatch):
    import tools.master_journal_workbook as j
    from copy import deepcopy
    monkeypatch.setattr(j,'REPORT_START_YEAR',2026);monkeypatch.setattr(j,'REPORT_MIN_END_YEAR',2026)
    snapshot=sample_snapshot()
    ordinary=dict(snapshot['items'][0],id='ordinary-third',close_time='2026-03-01T00:00:00Z',open_time='2026-03-01T00:00:00Z')
    snapshot['items'].append(ordinary)
    cash=dict(id='cash-tail',row_type='cashflow',symbol='CASHFLOW',account='BYBIT',open_time='2018-01-01T00:00:00Z',close_time='2018-01-01T00:00:00Z',net_profit=0,qty=0)
    snapshot['items'].append(cash)
    snapshot['items'].sort(key=lambda row:row.get('close_time') or row.get('open_time') or '',reverse=True)
    path=tmp_path/'small.xlsx';j._counter_build(snapshot,path,publish_recommendation_assets=False)
    book=load_workbook(path);ws=book['Trade Log'];before=j._saved_journal_map(book)[1]['Trade Log'];h=j._trade_log_header_map(ws)
    baseline=[copy(ws.cell(before['t1'],c).border) for c in range(1,52)]
    for cell in ws[before['cash-tail']]:
        cell.border=Border();cell.alignment=Alignment()
    manual=ws.cell(before['ordinary-third'],h['Entry Price']);manual.border=Border(left=Side(style='double',color='123456'));manual.font=Font(name='Arial',italic=True,color='123456')
    manual_style=copy(manual._style)
    book.save(path);book.close();j._saved_journal_seed(path)
    older=dict(snapshot['items'][0],id='older-import',symbol='OLDERUSDT',account='Bybit Demo',qty=1.25,entry_price=0.00123,exit_price=0.00134,net_profit=10,close_time='2020-01-01T00:00:00Z',open_time='2020-01-01T00:00:00Z')
    newest=dict(older,id='test-import',is_test_trade=True,close_time='2026-12-01T00:00:00Z',open_time='2026-12-01T00:00:00Z')
    requested=dict(items=[older,newest],balances=[],stats={'totals':{},'groups':{}})
    result=j.update_master_journal_workbook_data_only(path,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids={older['id'],newest['id']})
    assert result['ok'],result
    candidate=Path(result['candidate_path']);assert j.verify_saved_journal_workbook(candidate,expected_snapshot=requested)['ok']
    check=load_workbook(candidate);ws=check['Trade Log'];index=j._saved_journal_map(check)[1]['Trade Log'];h=j._trade_log_header_map(ws)
    order=[i for i,r in sorted(index.items(),key=lambda item:item[1])]
    assert order[0]=='test-import' and order[-2:] == ['older-import','cash-tail']
    assert [i for i in order if i in before]==list(sorted(before,key=before.get))
    assert ws.cell(index['test-import'],1).fill.fgColor.rgb[-6:]==j.TEST_TRADE_FILL
    assert ws.cell(index['older-import'],h['Entry Price']).number_format==j._trade_log_price_number_format(ws.cell(index['older-import'],h['Entry Price']))
    assert ws.cell(index['older-import'],h['Qty']).value==1.25
    for identity in ['older-import','test-import']:
        for col in range(1,52):
            cell=ws.cell(index[identity],col)
            assert cell.border==baseline[col-1],(identity,col,'saved trade border')
            if cell.value not in (None,''):assert cell.alignment.horizontal=='left',(identity,col)
    assert ws.cell(index['ordinary-third'],h['Entry Price']).border==Border(left=Side(style='double',color='123456'))
    assert ws.cell(index['ordinary-third'],h['Entry Price']).font.italic
    probe=Workbook().active['A1']
    for value,expected in [(0.09849000000000001,'0.00000'),(0.000000000012345,'0.000000000000000'),(1.23456789012345e-20,'0.'+'0'*34)]:
        probe.value=value
        actual_format=j._trade_log_price_number_format(probe)
        assert actual_format==expected if len(expected)<=32 else 'E+' in actual_format
    probe.value='=1/3';assert 'E+' in j._trade_log_price_number_format(probe)
    check.close()
    # An explicit sort, saved manual field/clear and authored row settings survive.
    book=load_workbook(path);ws=book['Trade Log'];ws.auto_filter.add_sort_condition('E4:E6');ws.row_dimensions[4].height=31;ws.cell(4,h['Notes'],'authored note');ws.cell(5,h['Entry Price']).value=None;book.save(path);book.close()
    custom=j.update_master_journal_workbook_data_only(path,requested,preserve_existing_layout=True,publish_recommendation_assets=False,_new_row_ids={older['id'],newest['id']})
    assert custom['ok'],custom
    check=load_workbook(custom['candidate_path']);ws=check['Trade Log'];index=j._saved_journal_map(check)[1]['Trade Log']
    assert all(index[i]==r for i,r in before.items())
    assert ws.auto_filter.sortState and ws.row_dimensions[4].height==31 and ws.cell(4,h['Notes']).value=='authored note'
    assert ws.cell(5,h['Entry Price']).value is None
    check.close()


def test_saved_stop_edits_refresh_owned_r_before_overlapping_import(tmp_path, monkeypatch):
    import tools.master_journal_workbook as j
    monkeypatch.setattr(j, 'REPORT_START_YEAR', 2025)
    monkeypatch.setattr(j, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setattr(j, 'assign_trade_numbers_and_create_folders', lambda *a, **k: {})
    monkeypatch.setattr(j, '_load_trade_allocations', lambda: {})
    base = dict(id='buy', row_type='trade', symbol='EURUSD', asset_class='fx', side='BUY',
                open_time='2025-12-31T15:00:00Z', close_time='2026-01-01T12:00:00Z',
                account='OANDA DEMO', entry_price=1.25, exit_price=1.125, stop_loss=1.21875,
                take_profit=1.5, r_multiple=-4., result_pct=-1.5, qty=1000, net_profit=-25)
    rows = [base,
            dict(base, id='sell', side='SELL', symbol='GBPUSD', exit_price=1.375, stop_loss=1.28125, take_profit=1),
            dict(base, id='manual', symbol='EURCAD', r_multiple=-3.7),
            dict(base, id='authored-equal', symbol='AUDCAD', manual_override_fields=['r_multiple']),
            dict(base, id='invalid', symbol='AUDUSD'),
            dict(base, id='formula', symbol='NZDUSD', is_test_trade=True),
            dict(base, id='unrelated', symbol='GBPCAD', r_multiple=None)]
    snapshot = dict(items=rows, balances=[], stats={})
    path = tmp_path/'trades.xlsx'
    assert j._counter_build(snapshot, path, publish_recommendation_assets=False)['ok']
    j._saved_journal_seed(path)
    wb = load_workbook(path)
    ws = wb['Trade Log']
    _, index, maps, _ = j._saved_journal_map(wb)
    h = maps[ws.title]
    index = index[ws.title]
    for rid, val in {'buy': 1.1875, 'sell': 1.375, 'manual': 1.1875, 'authored-equal': 1.1875, 'invalid': 1.25, 'formula': 1.1875}.items():
        ws.cell(index[rid], h['Stop Loss Price']).value = val
    formula = ws.cell(index['formula'], h['R-Multiple'])
    formula.value = '=-4'
    formula_coordinate = formula.coordinate
    ws.cell(index['manual'], h['Notes']).value = 'Keep this note'
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(path, 'Trade Log', formula_coordinate, -4)

    # A Resync source may offer unwritten derived values for unrelated rows.
    # The stop-only projection must use the values actually saved in Excel.
    offered = [dict(row, r_multiple=-4) if row['id'] == 'unrelated' else row for row in rows]
    projected = []

    def record_stats(items, balances):
        projected.append({row['id']: row['r_multiple'] for row in items})
        return {}

    pure = j.update_master_journal_workbook_data_only(path, dict(snapshot, items=offered),
        preserve_existing_layout=True, publish_recommendation_assets=False,
        _statistics_builder=record_stats, _stop_resync=True)
    assert pure['ok'], pure
    assert len(projected) == 2 and all(result['unrelated'] is None for result in projected)
    assert j.verify_saved_journal_workbook(Path(pure['candidate_path']))['ok']

    # Same saved package path as the actual overlapping import: old values for
    # both matching executions plus one new row. The BUY remains a genuine -2R.
    new = dict(base, id='new', symbol='USDCAD', open_time='2026-01-02T15:00:00Z',
               close_time='2026-01-02T16:00:00Z')
    result = j.update_master_journal_workbook_incremental(path, [*rows, new])
    assert result['ok'], result
    for _ in range(2):
        wb = load_workbook(path)
        ws = wb['Trade Log']
        _, mapped, headers, _ = j._saved_journal_map(wb)
        cols = headers[ws.title]
        def value(rid, label):
            return ws.cell(mapped[ws.title][rid], cols[label]).value
        assert value('buy','Stop Loss Price') == 1.1875
        assert value('buy','Stop Loss Distance') == .05
        assert value('buy','R-Multiple') == -2
        assert value('sell','Stop Loss Distance') == .1
        assert value('sell','R-Multiple') == -1
        assert value('manual','R-Multiple') == -3.7
        assert value('manual','Notes') == 'Keep this note'
        assert value('authored-equal','Stop Loss Distance') == .05
        assert value('authored-equal','R-Multiple') == -4
        assert value('invalid','Stop Loss Price') == 1.25
        assert value('invalid','Stop Loss Distance') is None
        assert value('invalid','R-Multiple') is None
        assert value('formula','R-Multiple') == '=-4'
        assert value('unrelated','R-Multiple') is None
        assert set(mapped[ws.title]) == {r['id'] for r in [*rows, new]}
        wb.close()
        assert j.update_master_journal_workbook_incremental(path, rows)['ok']

    wb = load_workbook(path)
    ws = wb['Trade Log']
    _, mapped, headers, _ = j._saved_journal_map(wb)
    cols = headers[ws.title]
    ws.cell(mapped[ws.title]['invalid'], cols['Stop Loss Price']).value = 1.1875
    formula_coordinate = ws.cell(mapped[ws.title]['formula'], cols['R-Multiple']).coordinate
    wb.save(path)
    wb.close()
    _seed_formula_cached_value(path, 'Trade Log', formula_coordinate, -4)
    assert j.update_master_journal_workbook_incremental(path, rows)['ok']
    wb = load_workbook(path, data_only=True)
    ws = wb['Trade Log']
    _, mapped, headers, _ = j._saved_journal_map(wb)
    invalid_row = mapped[ws.title]['invalid']
    assert ws.cell(invalid_row, headers[ws.title]['Stop Loss Distance']).value == .05
    assert ws.cell(invalid_row, headers[ws.title]['R-Multiple']).value == -2
    assert ws[formula_coordinate].value == -4
    wb.close()


def test_saved_trade_log_open_time_order_keeps_records_and_filter_in_sync(tmp_path, monkeypatch):
    from openpyxl.comments import Comment
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.worksheet.datavalidation import DataValidation
    from xml.etree import ElementTree as ET
    from io import BytesIO
    from zipfile import ZipFile
    import tools.master_journal_workbook as journal

    monkeypatch.setattr(journal, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(journal, 'REPORT_MIN_END_YEAR', 2026)
    monkeypatch.setattr(journal, 'assign_trade_numbers_and_create_folders', lambda *a, **k: {})
    monkeypatch.setattr(journal, '_load_trade_allocations', lambda: {})
    seed = sample_snapshot()['items'][0]
    def trade(identity, opened, closed, **extra):
        return dict(seed, **dict(extra, id=identity, trade_number=None, raw_refs={},
                    open_time=f'2026-{opened}T03:00:00Z', close_time=f'2026-{closed}T03:00:00Z'))

    existing = [
        trade('existing-tie', '04-01', '04-08'),
        trade('opens-earlier-closes-later', '02-01', '11-01'),
        dict(id='saved-cashflow', row_type='cashflow', account='BYBIT DEMO',
             symbol='CASHFLOW', open_time='2026-01-05T03:00:00Z',
             close_time='2026-01-05T03:00:00Z', net_profit=0, qty=0),
    ]
    new = [
        trade('backfill', '01-01', '12-01', result_pct=-0.1, net_profit=-9),
        trade('incoming-tie', '04-01', '04-02', is_test_trade=True),
        trade('newest', '05-01', '05-02', result_pct=0.2, net_profit=12),
    ]
    path = tmp_path / 'saved.xlsx'
    assert journal._counter_build(dict(items=existing, balances=[], stats={}), path,
                                  publish_recommendation_assets=False)['ok']
    book = load_workbook(path)
    ws = book['Trade Log']
    # Leave one interior vacant slot and a sparse formatting-only tail, much
    # farther down than the next record. Neither is an additional trade.
    ws.insert_rows(5)
    index = journal._saved_journal_map(book)[1][ws.title]
    headers = journal._trade_log_header_map(ws)
    end = max(index.values())
    identity_col = get_column_letter(headers['Row ID'])
    ws.auto_filter.ref = f'A3:{identity_col}{end}'
    ws.auto_filter.add_sort_condition(f'B4:B{end}', descending=True)
    ws.auto_filter.add_filter_column(headers['Account'] - 1, ['BYBIT DEMO'])
    tracked = index['existing-tie']
    ws.cell(tracked, headers['Notes'], 'authored note').comment = Comment('identity-bound comment', 'Test')
    ws.cell(tracked, 1, 'C991').hyperlink = 'https://example.invalid/existing-tie'
    ws.row_dimensions[tracked].height = 31
    ws.row_dimensions[tracked].hidden = True
    ws['A500'].font = Font(italic=True)
    ws.conditional_formatting.add(f'C{tracked}:D{tracked}', FormulaRule(formula=[f'$B{tracked}>0'], font=Font(bold=True)))
    dv = DataValidation(type='list', formula1='"Yes,No"')
    ws.add_data_validation(dv)
    dv.add(f'A{tracked}')
    authored = book.create_sheet('Authored links')
    authored['A1'] = f"='Trade Log'!A{tracked}"
    authored['A2'] = 'Jump to existing trade'
    from openpyxl.worksheet.hyperlink import Hyperlink
    authored['A2'].hyperlink = Hyperlink(ref='A2', location=f"'Trade Log'!A{tracked}")
    target_formula = ws.cell(tracked, headers['Early Close'])
    target_formula.value = '=1+1'
    old_formula = target_formula.coordinate
    ws.print_title_rows = '1:3'
    book.save(path)
    book.close()
    ns = '{' + journal._SPREADSHEETML_NAMESPACE + '}'
    template = path.read_bytes()
    with ZipFile(BytesIO(template)) as before, ZipFile(path, 'w') as after:
        part = journal._worksheet_ooxml_part_name(before, 'Trade Log')
        doc = ET.fromstring(before.read(part))
        fcell = next(cell for cell in doc.findall('.//'+ns+'c') if cell.get('r') == old_formula)
        fcell.find(ns+'v').text = '2'
        work_xml = ET.fromstring(before.read('xl/workbook.xml'))
        tab = next(node for node in work_xml.findall(ns+'sheets/'+ns+'sheet') if node.get('name') == 'Trade Log')
        chain = ET.Element(ns+'calcChain')
        ET.SubElement(chain, ns+'c', r=old_formula, i=tab.get('sheetId'))
        for name in before.namelist():
            payload = before.read(name)
            if name == part:
                payload = journal._saved_journal_xml(doc, payload)
            elif name == '[Content_Types].xml':
                types = ET.fromstring(payload)
                folder = types.tag.rsplit('}', 1)[0] + '}'
                ET.SubElement(types, folder+'Override', PartName='/xl/calcChain.xml',
                              ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.calcChain+xml')
                payload = journal._saved_journal_xml(types, payload)
            elif name == 'xl/_rels/workbook.xml.rels':
                rels = ET.fromstring(payload)
                folder = rels.tag.rsplit('}', 1)[0] + '}'
                ET.SubElement(rels, folder+'Relationship', Id='rIdJob12CalcChain', Target='calcChain.xml',
                              Type=journal._OFFICE_DOCUMENT_RELATIONSHIP_NAMESPACE+'/calcChain')
                payload = journal._saved_journal_xml(rels, payload)
            after.writestr(name, payload)
        after.writestr('xl/calcChain.xml', ET.tostring(chain))
    journal._saved_journal_seed(path)

    result = journal.update_master_journal_workbook_incremental(path, new)
    assert result['ok'] and set(result['inserted_row_ids']) == {row['id'] for row in new}
    assert journal.verify_saved_journal_workbook(path)['ok']
    reopened = load_workbook(path)
    sheet = reopened['Trade Log']
    final = journal._saved_journal_map(reopened)[1][sheet.title]
    assert list(sorted(final, key=final.get)) == [
        'newest', 'existing-tie', 'incoming-tie', 'opens-earlier-closes-later', 'saved-cashflow', 'backfill']
    assert sorted(final.values()) == list(range(4, 10))
    assert sheet.auto_filter.ref == f'A3:{identity_col}9'
    assert sheet.auto_filter.sortState.ref == f'A4:{identity_col}9'
    assert sheet.auto_filter.sortState.sortCondition[0].ref == 'B4:B9'
    assert list(sheet.auto_filter.filterColumn[0].filters.filter) == ['BYBIT DEMO']
    at = final['existing-tie']
    assert sheet.row_dimensions[at].height == 31 and sheet.row_dimensions[at].hidden
    assert sheet.cell(at, headers['Notes']).comment.text == 'identity-bound comment'
    assert sheet.cell(at, 1).hyperlink.target == 'https://example.invalid/existing-tie'
    assert sheet['A500'].font.italic
    assert any(str(r.sqref) == f'A{at}' and r.formula1 == '"Yes,No"' for r in sheet.data_validations.dataValidation)
    assert any(str(k.sqref) == f'C{at}:D{at}' and rules[0].formula == [f'$B{at}>0']
               for k, rules in sheet.conditional_formatting._cf_rules.items())
    assert reopened['Authored links']['A1'].value == f"='Trade Log'!A{at}"
    assert reopened['Authored links']['A2'].hyperlink.location == f"'Trade Log'!A{at}"
    assert sheet.print_title_rows == '$1:$3'
    moved_formula = sheet.cell(at, headers['Early Close'])
    assert moved_formula.value == '=1+1'
    assert sheet.cell(final['newest'], 1).fill.fgColor.rgb[-6:] == journal.PROFIT_FILL
    assert sheet.cell(final['incoming-tie'], 1).fill.fgColor.rgb[-6:] == journal.TEST_TRADE_FILL
    assert sheet.cell(final['backfill'], 1).fill.fgColor.rgb[-6:] == journal.LOSS_FILL
    reopened.close()
    with ZipFile(path) as package:
        workbook_xml = ET.fromstring(package.read('xl/workbook.xml'))
        calc_chain = ET.fromstring(package.read('xl/calcChain.xml'))
        assert calc_chain.find(ns+'c').get('r') == moved_formula.coordinate
        raw_sheet = ET.fromstring(package.read(journal._worksheet_ooxml_part_name(package, 'Trade Log')))
        cached = next(cell for cell in raw_sheet.findall('.//'+ns+'c') if cell.get('r') == moved_formula.coordinate)
        assert cached.find(ns+'v').text == '2'
    index_in_book = reopened.sheetnames.index('Trade Log')
    name, = [n for n in workbook_xml.findall(ns+'definedNames/'+ns+'definedName')
             if journal._saved_journal_filter_name_matches(n, 'Trade Log', index_in_book, f'A3:{identity_col}9')]
    assert name.get('hidden') == '1'
    repeated = journal.update_master_journal_workbook_incremental(path, new)
    assert repeated['ok'] and not repeated['inserted_row_ids']
    check = load_workbook(path)
    assert journal._saved_journal_map(check)[1]['Trade Log'] == final
    check.close()
    # A verification refusal can never be an after-the-fact rejection of an
    # already replaced canonical workbook.
    later = trade('later', '06-01', '06-02')
    assert journal.update_master_journal_workbook_incremental(path, [later])['ok']
    workbook = load_workbook(path)
    assert journal._saved_journal_map(workbook)[1]['Trade Log']['later'] == 4
    workbook.close()
    original = path.read_bytes()
    with monkeypatch.context() as patch:
        called = []
        def reject(candidate, **kwargs):
            called.append(Path(candidate))
            return {'ok': False, 'error': 'stale_trade_log_filter_coverage'}
        patch.setattr(journal, 'verify_saved_journal_workbook', reject)
        with pytest.raises(ValueError, match='Prepared incremental workbook failed verification'):
            journal.update_master_journal_workbook_incremental(path, [new[0]])
        assert len(called) == 1 and called[0] != path
    assert path.read_bytes() == original


def test_saved_trade_log_preserves_a_partial_descending_open_time_sort(tmp_path, monkeypatch):
    import tools.master_journal_workbook as journal
    from zipfile import ZipFile

    monkeypatch.setattr(journal, 'REPORT_START_YEAR', 2026)
    monkeypatch.setattr(journal, 'REPORT_MIN_END_YEAR', 2026)
    path = tmp_path / 'authored-partial-sort.xlsx'
    assert journal._counter_build(sample_snapshot(), path, publish_recommendation_assets=False)['ok']
    book = load_workbook(path)
    try:
        ws = book['Trade Log']
        headers = journal._trade_log_header_map(ws)
        end = max(journal._saved_journal_map(book)[1]['Trade Log'].values())
        bottom = get_column_letter(headers['Row ID']) + str(end)
        sort_col = get_column_letter(headers['Open Time'])
        ws.auto_filter.ref = 'A3:' + bottom
        ws.auto_filter.add_sort_condition(f'{sort_col}4:{sort_col}4', descending=True)
        ws.auto_filter.sortState.ref = 'A4:' + bottom
        book.save(path)
        with ZipFile(path) as package:
            sheet_xml = ET.fromstring(package.read(journal._worksheet_ooxml_part_name(package, ws.title)))
            assert not journal._saved_journal_normal_trade_order(ws, headers, sheet_xml)
            sort = journal._saved_journal_open_sort(headers, sheet_xml)
            assert sort is not None
            sort[1].set('ref', f'{sort_col}4:{sort_col}{end}')
            assert journal._saved_journal_normal_trade_order(ws, headers, sheet_xml)
    finally:
        book.close()


def test_journal_builder_reuses_trade_log_headers_when_formatting(tmp_path, monkeypatch):
    import tools.master_journal_workbook as journal

    monkeypatch.setattr(journal, "REPORT_START_YEAR", 2026)
    monkeypatch.setattr(journal, "REPORT_MIN_END_YEAR", 2026)
    formatted = []
    original = journal._apply_trade_log_row_number_formats

    def format_row(ws, row_idx, row, *, headers=None):
        formatted.append(headers)
        return original(ws, row_idx, row, headers=headers)

    monkeypatch.setattr(journal, "_apply_trade_log_row_number_formats", format_row)
    path = tmp_path / "formatting.xlsx"
    journal._counter_build(sample_snapshot(), path, publish_recommendation_assets=False)
    assert len(formatted) >= 2
    assert formatted[0] and all(headers is formatted[0] for headers in formatted)
