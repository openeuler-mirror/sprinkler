"""多机 SVM 打流结果矩阵 Excel 导出。"""

REPORT_FILENAME = "svm_os_mesh_summary.xlsx"


def build_os_mesh_matrix(os_hosts, pair_results, expected_cards):
    """Build the OS-to-OS result matrix.

    Rows and columns are the participating CPU OS hosts (including the local
    source OS). Only actually executed directions (source -> target) have a
    cell entry; the opposite direction and diagonal stay blank.
    """
    hosts = []
    for host in os_hosts or []:
        host_text = str(host or "").strip()
        if host_text and host_text not in hosts:
            hosts.append(host_text)
    cells = {}
    for result in pair_results or []:
        source = str(result.get("source") or "")
        target = str(result.get("target") or "")
        if source not in hosts or target not in hosts or source == target:
            continue
        success = int(result.get("success") or 0)
        cells[(source, target)] = {
            "text": f"{success}/{expected_cards}",
            "pass": bool(result.get("pass")) and success == expected_cards,
        }
    return hosts, cells


def write_os_mesh_report(path, os_hosts, pair_results, expected_cards):
    """Write the OS mesh pass/fail matrix as an xlsx workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    hosts, cells = build_os_mesh_matrix(os_hosts, pair_results, expected_cards)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "OS Mesh"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "B2"

    thin = Side(style="thin", color="B8C2CC")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")
    header_fill = PatternFill("solid", fgColor="5B9BD5")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    row_fill = PatternFill("solid", fgColor="D9EAF7")
    row_font = Font(name="Calibri", size=10, bold=True)
    value_font = Font(name="Calibri", size=10)
    green_fill = PatternFill("solid", fgColor="C6EFCE")
    green_font = Font(name="Calibri", size=10, bold=True, color="006100")
    red_fill = PatternFill("solid", fgColor="FFC7CE")
    red_font = Font(name="Calibri", size=10, bold=True, color="9C0006")

    corner = sheet.cell(1, 1, "源OS \\ 目的OS")
    corner.fill = header_fill
    corner.font = header_font
    corner.border = border
    corner.alignment = center
    sheet.row_dimensions[1].height = 28

    for column, target in enumerate(hosts, 2):
        cell = sheet.cell(1, column, target)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
        cell.alignment = center
        sheet.column_dimensions[get_column_letter(column)].width = max(
            14, min(36, len(target) + 3))

    first_width = max([20] + [len(host) + 3 for host in hosts])
    sheet.column_dimensions["A"].width = min(36, first_width)

    for row, source in enumerate(hosts, 2):
        sheet.row_dimensions[row].height = 22
        row_cell = sheet.cell(row, 1, source)
        row_cell.fill = row_fill
        row_cell.font = row_font
        row_cell.border = border
        row_cell.alignment = center
        for column, target in enumerate(hosts, 2):
            cell = sheet.cell(row, column)
            cell.border = border
            cell.alignment = center
            cell.number_format = "@"
            entry = cells.get((source, target))
            if entry is None:
                continue
            cell.value = entry["text"]
            if entry["pass"]:
                cell.fill = green_fill
                cell.font = green_font
            else:
                cell.fill = red_fill
                cell.font = red_font

    workbook.save(str(path))
