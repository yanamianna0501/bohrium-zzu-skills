"""Translate detected page-local grids into loss-aware table representations."""

from html import escape


def table_formats(rows, spans, uncertain_cells):
    width = max(map(len, rows), default=0)
    if not width:
        return "", ""
    by_origin = {(span["row"], span["column"]): span for span in spans}
    covered = {
        (row, col)
        for span in spans
        for row in range(span["row"], span["row"] + span["rowspan"])
        for col in range(span["column"], span["column"] + span["colspan"])
        if (row, col) != (span["row"], span["column"])
    }
    uncertain = {(cell["row"], cell["column"]) for cell in uncertain_cells}

    def markdown_value(value):
        return escape(value).replace("|", "&#124;").replace("\n", "<br>").replace("\r", "")

    markdown = ["| " + " | ".join(f"Column {index}" for index in range(1, width + 1)) + " |",
                "| " + " | ".join("---" for _ in range(width)) + " |"]
    html = ["<table>"]
    for row_index, row in enumerate(rows):
        html.append("  <tr>")
        values = []
        for col in range(width):
            value = row[col] if col < len(row) else None
            position = (row_index, col)
            if position in covered:
                values.append("")
                continue
            unresolved = position in uncertain or value is None
            values.append("[unresolved]" if unresolved else markdown_value(value))
            attributes = ' data-boundary="uncertain"' if unresolved else ""
            if span := by_origin.get(position):
                for attr in ("rowspan", "colspan"):
                    if span[attr] > 1:
                        attributes += f' {attr}="{span[attr]}"'
            cell_text = escape(value or "").replace("\n", "<br>")
            html.append(f"    <td{attributes}>{cell_text}</td>")
        markdown.append("| " + " | ".join(values) + " |")
        html.append("  </tr>")
    html.append("</table>")
    return "\n".join(markdown), "\n".join(html)


def boundary_groups(values, tolerance=1.5):
    groups = []
    for value in sorted(values):
        if not groups or value - groups[-1][0] > tolerance:
            groups.append([])
        groups[-1].append(value)
    return [sum(group) / len(group) for group in groups]


def normalize_table(table, origin, text_issue):
    rows = [list(row) for row in table.extract()]
    if not rows or not any(value and value.strip() for row in rows for value in row):
        return None
    cells = [list(row.cells) for row in table.rows]
    width = max(max(map(len, rows)), max(map(len, cells), default=0))
    rows = [row + [None] * (width - len(row)) for row in rows]
    cells = [row + [None] * (width - len(row)) for row in cells]

    def box(values):
        return [round(float(value) - origin[axis % 2], 2) for axis, value in enumerate(values)]

    boxes = [cell for row in cells for cell in row if cell is not None]
    x_edges = boundary_groups([cell[index] for cell in boxes for index in (0, 2)])
    y_edges = boundary_groups([cell[index] for cell in boxes for index in (1, 3)])
    spans = []
    covered = set()
    if len(x_edges) == width + 1 and len(y_edges) == len(rows) + 1 and len(cells) == len(rows):
        for row_index, row in enumerate(cells):
            for col, cell in enumerate(row):
                if cell is None:
                    continue
                x0, y0, x1, y1 = cell
                start_col = min(range(len(x_edges)), key=lambda index: abs(x_edges[index] - x0))
                end_col = min(range(len(x_edges)), key=lambda index: abs(x_edges[index] - x1))
                start_row = min(range(len(y_edges)), key=lambda index: abs(y_edges[index] - y0))
                end_row = min(range(len(y_edges)), key=lambda index: abs(y_edges[index] - y1))
                if (start_row, start_col) != (row_index, col):
                    continue
                if end_row <= start_row or end_col <= start_col:
                    continue
                positions = {
                    (r, c) for r in range(start_row, end_row) for c in range(start_col, end_col)
                    if (r, c) != (start_row, start_col)
                }
                if not positions or positions & covered:
                    continue
                if all(cells[r][c] is None and rows[r][c] is None for r, c in positions):
                    spans.append({"row": row_index, "column": col,
                                  "rowspan": end_row - start_row, "colspan": end_col - start_col})
                    covered.update(positions)
    uncertain = []
    for row_index, row in enumerate(rows):
        for col, value in enumerate(row):
            if (row_index, col) in covered:
                continue
            if value is not None and (issue := text_issue(value)):
                uncertain.append({"row": row_index, "column": col, "reason": issue, "raw_text": value})
                row[col] = None
            elif value is None or row_index >= len(cells) or cells[row_index][col] is None:
                uncertain.append({"row": row_index, "column": col, "reason": "cell_or_boundary_unresolved"})
    markdown, html = table_formats(rows, spans, uncertain)
    return {
        "bbox": box(table.bbox), "rows": rows, "row_count": len(rows), "column_count": width,
        "cell_bboxes": [[box(cell) if cell is not None else None for cell in row] for row in cells],
        "merged_cells": spans, "uncertain_cells": uncertain, "markdown": markdown, "html": html,
        "method": "ruled_grid", "header_row": None,
    }


def find_tables(page, origin, text_issue):
    detected = page.find_tables()
    for table in getattr(detected, "tables", detected):
        if normalized := normalize_table(table, origin, text_issue):
            yield normalized
