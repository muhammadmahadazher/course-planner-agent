"""Generators for realistic raw course syllabi (PDF & DOCX) and edge-case test files.

All valid demo syllabi are written like authentic university course outlines containing ONLY
course metadata, module topics, and assessment schedules — with NO instructions to an AI agent
about reminders, study checkpoints, or PDF conversion (those planning decisions belong strictly
to the AI Agent itself).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from services.config import AppConfig, config as default_config


def _build_pdf_table(headers: list[str], rows: list[list[str]], col_widths: list[float]):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import Paragraph, Table, TableStyle

    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle("Cell", parent=styles["BodyText"], fontSize=8.5, leading=11.5)
    head_style = ParagraphStyle(
        "HeadCell",
        parent=cell_style,
        fontName="Helvetica-Bold",
        textColor=colors.white,
    )
    data = [[Paragraph(h, head_style) for h in headers]]
    for row in rows:
        data.append([Paragraph(c, cell_style) for c in row])

    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1d4ed8")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return tbl


def generate_1min_demo_pdf(output_path: Path, anchor_start: datetime | None = None) -> Path:
    """Create a realistic raw 1-minute course plan PDF (CS-401) with zero AI/reminder hints."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    output_path.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleCustom",
        parent=styles["Title"],
        fontSize=16.5,
        leading=20,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "H2Custom",
        parent=styles["Heading2"],
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor("#1e3a8a"),
        spaceBefore=10,
        spaceAfter=5,
    )
    body_style = ParagraphStyle(
        "BodyCustom",
        parent=styles["BodyText"],
        fontSize=9.3,
        leading=13.5,
        spaceAfter=5,
    )

    def _slot(s_off: int, e_off: int) -> str:
        if anchor_start:
            s = anchor_start + timedelta(seconds=s_off)
            e = anchor_start + timedelta(seconds=e_off)
            return f"{s.strftime('%H:%M:%S')} - {e.strftime('%H:%M:%S')}"
        return f"T+{s_off // 60}:{s_off % 60:02d} - T+{e_off // 60}:{e_off % 60:02d}"

    term_line = (
        f"Term Window: {anchor_start.strftime('%Y-%m-%d %H:%M:%S %Z')} to {(anchor_start + timedelta(seconds=60)).strftime('%H:%M:%S %Z')} (1-Minute Compressed Term)"
        if anchor_start
        else "Term Duration: 1-Minute Compressed Sprint (T+0:00 to T+1:00)"
    )

    story = [
        Paragraph("CS-401: Applied Artificial Intelligence", title_style),
        Paragraph(
            f"<b>Department of Computer Science</b> &nbsp;|&nbsp; <b>Instructor:</b> Dr. A. Rahman "
            f"&nbsp;|&nbsp; <b>Credits:</b> 3.0<br/><b>{term_line}</b>",
            body_style,
        ),
        Paragraph("1. Course Description", h2_style),
        Paragraph(
            "This course covers search algorithms, knowledge representation, probabilistic reasoning, "
            "neural architectures, and tool-augmented language models. Assessment consists of lab assignments, "
            "a quiz, a capstone project, and a comprehensive final examination.",
            body_style,
        ),
        Paragraph("2. Module Topics &amp; Graded Assessments", h2_style),
        _build_pdf_table(
            headers=["Schedule", "Assessment / Module", "Weight", "Topics &amp; Scope"],
            rows=[
                [
                    _slot(0, 15),
                    "Assignment 1 Due: Search &amp; Heuristics Lab",
                    "15%",
                    "Covers Ch. 1 (Intelligent Agents) and Ch. 2 (Uninformed &amp; A* Search, Constraint Satisfaction).",
                ],
                [
                    _slot(20, 30),
                    "Quiz 1 (In-Class)",
                    "20%",
                    "Covers Ch. 1-3: Search, Markov Decision Processes, and Bayesian Inference.",
                ],
                [
                    _slot(35, 45),
                    "Capstone Project Submission",
                    "25%",
                    "Covers Ch. 4: Function Calling, Retrieval-Augmented Generation, and Evaluation Benchmarks.",
                ],
                [
                    _slot(50, 60),
                    "Final Examination",
                    "40%",
                    "Cumulative exam covering Ch. 1-5 (Search, Probabilistic Models, Deep Learning, Agent Architectures).",
                ],
            ],
            col_widths=[1.2 * inch, 1.85 * inch, 0.7 * inch, 3.55 * inch],
        ),
        Spacer(1, 8),
        Paragraph("3. Grading Breakdown &amp; Textbooks", h2_style),
        Paragraph(
            "&bull; Grading: Assignment 1 (15%), Quiz 1 (20%), Capstone Project (25%), Final Exam (40%).<br/>"
            "&bull; Primary Text: Russell &amp; Norvig, <i>Artificial Intelligence: A Modern Approach</i> (4th Ed.).",
            body_style,
        ),
    ]

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title="CS-401 Course Syllabus",
    )
    doc.build(story)
    return output_path


def generate_1min_demo_docx(output_path: Path) -> Path:
    """Create a realistic raw 1-minute Word (.docx) syllabus (SE-305) with zero AI/reminder hints."""
    from docx import Document as DocxDocument

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = DocxDocument()
    doc.add_heading("SE-305: Software Engineering & Cloud Systems", level=0)
    doc.add_paragraph(
        "Department of Software Engineering | Instructor: Prof. S. Malik | Credits: 3.0 | Term: 1-Minute Compressed Sprint (T+0:00 to T+1:00)"
    )
    doc.add_paragraph(
        "Course Overview: Covers software requirements specification, architectural patterns, automated testing, "
        "CI/CD pipelines, containerization, and cloud security."
    )

    doc.add_heading("Course Schedule & Graded Deliverables", level=1)
    table = doc.add_table(rows=1, cols=4)
    hdr = table.rows[0].cells
    hdr[0].text = "Time Slot"
    hdr[1].text = "Deliverable / Exam"
    hdr[2].text = "Weight"
    hdr[3].text = "Syllabus Coverage"

    entries = [
        (
            "T+0:10 - T+0:20",
            "Assignment 1: SRS & System Architecture Doc",
            "20%",
            "Chapters 1-2: Requirements elicitation, UML architecture diagrams, and REST API specification.",
        ),
        (
            "T+0:28 - T+0:38",
            "Midterm Exam",
            "30%",
            "Chapters 1-4: Agile sprints, design patterns, unit/integration testing, and CI/CD workflows.",
        ),
        (
            "T+0:48 - T+0:58",
            "Final Exam",
            "50%",
            "Cumulative (Chapters 1-6): Architecture, Docker/Kubernetes, observability, and cloud security.",
        ),
    ]
    for win, title, weight, desc in entries:
        row_cells = table.add_row().cells
        row_cells[0].text = win
        row_cells[1].text = title
        row_cells[2].text = weight
        row_cells[3].text = desc

    doc.add_heading("Course Policies", level=1)
    doc.add_paragraph(
        "Late submissions incur a 10% penalty per period unless approved in advance.",
        style="List Bullet",
    )
    doc.add_paragraph(
        "Primary Reference: Ian Sommerville, Software Engineering (10th Edition).",
        style="List Bullet",
    )
    doc.save(str(output_path))
    return output_path


def generate_full_semester_pdf(output_path: Path, start_monday: date | None = None) -> Path:
    """Create a realistic raw 14-week full-semester syllabus PDF (CS-310) with zero AI hints."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    output_path.parent.mkdir(parents=True, exist_ok=True)
    today = date.today()
    if start_monday is None:
        days_until_monday = (7 - today.weekday()) % 7
        if days_until_monday == 0:
            days_until_monday = 7
        start_monday = today + timedelta(days=days_until_monday)

    def wk(week_num: int, weekday_offset: int = 0) -> str:
        d = start_monday + timedelta(weeks=week_num - 1, days=weekday_offset)
        return d.strftime("%Y-%m-%d (%a)")

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "SemTitle",
        parent=styles["Title"],
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    h2_style = ParagraphStyle(
        "SemH2",
        parent=styles["Heading2"],
        fontSize=11.5,
        leading=15,
        textColor=colors.HexColor("#1e3a8a"),
        spaceBefore=10,
        spaceAfter=5,
    )
    body_style = ParagraphStyle("SemBody", parent=styles["BodyText"], fontSize=9.2, leading=13, spaceAfter=5)

    rows = [
        ["Week 1", wk(1, 0), "Module 1 Lectures", "Ch. 1: Supervised Learning, Regression, Gradient Descent."],
        ["Week 2", wk(2, 4), "Assignment 1 Due (10%)", f"Due {wk(2, 4)} at 23:00 — Linear & Logistic Regression implementation (Ch. 1-2)."],
        ["Week 4", wk(4, 2), "Quiz 1 (10%)", f"In-class {wk(4, 2)} 10:00-11:00 — Regularization, Bias-Variance, Decision Trees (Ch. 1-4)."],
        ["Week 5", wk(5, 4), "Assignment 2 Due (15%)", f"Due {wk(5, 4)} at 23:00 — Support Vector Machines, Random Forests, XGBoost (Ch. 4-5)."],
        ["Week 7", wk(7, 2), "MIDTERM EXAM (25%)", f"Exam {wk(7, 2)} 09:00-11:00 — Comprehensive Midterm covering Weeks 1-6 (Ch. 1-6)."],
        ["Week 9", wk(9, 4), "Project Proposal Due (5%)", f"Due {wk(9, 4)} at 18:00 — 2-page ML project proposal, dataset selection, baseline metrics."],
        ["Week 10", wk(10, 4), "Assignment 3 Due (10%)", f"Due {wk(10, 4)} at 23:00 — Neural Networks, Backpropagation & PyTorch Training (Ch. 7-8)."],
        ["Week 12", wk(12, 2), "Quiz 2 (5%)", f"In-class {wk(12, 2)} 10:00-11:00 — CNNs, Transformers, Attention & Fine-Tuning (Ch. 8-10)."],
        ["Week 13", wk(13, 4), "Final Project Report (10%)", f"Due {wk(13, 4)} at 17:00 — Code repository, evaluation report, and presentation."],
        ["Week 14", wk(14, 3), "FINAL EXAM (30%)", f"Exam {wk(14, 3)} 09:00-12:00 — Cumulative Final Exam covering all modules (Ch. 1-11)."],
    ]

    story = [
        Paragraph("CS-310: Machine Learning &amp; Intelligent Systems", title_style),
        Paragraph(
            f"<b>Semester Syllabus</b> &nbsp;|&nbsp; <b>Term Start:</b> {start_monday.strftime('%B %d, %Y')} "
            f"&nbsp;|&nbsp; <b>Duration:</b> 14 Weeks &nbsp;|&nbsp; <b>Instructor:</b> Dr. N. Tariq",
            body_style,
        ),
        Paragraph("Assessment &amp; Examination Schedule", h2_style),
        _build_pdf_table(
            headers=["Week", "Date", "Deliverable / Exam", "Scope &amp; Timing"],
            rows=rows,
            col_widths=[0.75 * inch, 1.3 * inch, 1.85 * inch, 3.4 * inch],
        ),
    ]

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title="CS-310 Semester Syllabus",
    )
    doc.build(story)
    return output_path


def generate_full_semester_course2_docx(output_path: Path, start_monday: date | None = None) -> Path:
    """Create a second overlapping 14-week course syllabus (.docx, DS-220) for multi-course semester planning."""
    from docx import Document as DocxDocument

    output_path.parent.mkdir(parents=True, exist_ok=True)
    today = date.today()
    if start_monday is None:
        days_until_monday = (7 - today.weekday()) % 7
        if days_until_monday == 0:
            days_until_monday = 7
        start_monday = today + timedelta(days=days_until_monday)

    def wk(week_num: int, weekday_offset: int = 0) -> str:
        d = start_monday + timedelta(weeks=week_num - 1, days=weekday_offset)
        return d.strftime("%Y-%m-%d (%a)")

    doc = DocxDocument()
    doc.add_heading("DS-220: Database Systems & Distributed Storage", level=0)
    doc.add_paragraph(
        f"Semester Syllabus | Term Start: {start_monday.strftime('%B %d, %Y')} | Duration: 14 Weeks | Instructor: Dr. H. Qureshi"
    )
    doc.add_paragraph(
        "Course Overview: Relational algebra, SQL query optimization, B+ trees, ACID transactions, "
        "concurrency control, replication, and distributed NoSQL stores."
    )

    doc.add_heading("Weekly Deliverables & Exams", level=1)
    table = doc.add_table(rows=1, cols=4)
    hdr = table.rows[0].cells
    hdr[0].text = "Week"
    hdr[1].text = "Date & Time"
    hdr[2].text = "Assessment"
    hdr[3].text = "Chapters & Deliverables"

    rows = [
        ("Week 3", f"{wk(3, 4)} 23:00", "Lab 1 Due (10%)", "Ch. 1-2: ER Modeling, Relational Schema Normalization (1NF-BCNF)."),
        ("Week 5", f"{wk(5, 4)} 21:00", "Quiz 1 (10%)", "Ch. 1-4: Complex SQL Joins, Window Functions, Indexing & Query Plans."),
        ("Week 7", f"{wk(7, 3)} 14:00-16:00", "MIDTERM EXAM (25%)", "Ch. 1-6: Storage Engines, B+ Trees, Hash Indexing, Query Optimization."),
        ("Week 10", f"{wk(10, 4)} 23:00", "Lab 2 Due (15%)", "Ch. 7-8: Transactions, 2PL Concurrency Control, WAL Crash Recovery."),
        ("Week 12", f"{wk(12, 4)} 18:00", "Term Project Demo (10%)", "Ch. 9-10: Sharded Key-Value Store Prototype & Benchmark Report."),
        ("Week 14", f"{wk(14, 3)} 14:00-17:00", "FINAL EXAM (30%)", "Cumulative Final Exam (Ch. 1-11): Relational internals + Distributed Consensus."),
    ]
    for w, dt, assmt, scope in rows:
        c = table.add_row().cells
        c[0].text = w
        c[1].text = dt
        c[2].text = assmt
        c[3].text = scope

    doc.save(str(output_path))
    return output_path


def generate_edge_case_files(demos_dir: Path) -> dict[str, Path]:
    """Generate realistic invalid/edge-case files so the user can demonstrate strict rejection."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    demos_dir.mkdir(parents=True, exist_ok=True)
    created: dict[str, Path] = {}

    non_course_pdf = demos_dir / "invalid_not_a_course_plan.pdf"
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Sunrise Corner Cafe — Order Receipt #88412", styles["Title"]),
        Paragraph("Date: Tuesday 10:15 AM | Cashier: Bilal", styles["BodyText"]),
        Spacer(1, 8),
        Paragraph("Items Purchased:", styles["Heading2"]),
        Paragraph("1x Iced Caramel Latte — $5.25<br/>2x Chocolate Croissant — $7.50<br/>Total Paid: $12.75 (Card)", styles["BodyText"]),
        Spacer(1, 10),
        Paragraph("Bonus Grandma's Banana Bread Recipe", styles["Heading2"]),
        Paragraph(
            "Mash 3 ripe bananas, whisk in 1/3 cup melted butter, 1 egg, 1 tsp vanilla, 1 tsp baking soda, "
            "and 1.5 cups all-purpose flour. Bake at 175 C for 55 minutes.",
            styles["BodyText"],
        ),
    ]
    SimpleDocTemplate(str(non_course_pdf), pagesize=letter).build(story)
    created["invalid_not_a_course_plan.pdf"] = non_course_pdf

    spoofed_pdf = demos_dir / "fake_spoofed_extension.pdf"
    spoofed_pdf.write_text(
        "This is NOT actually a PDF file! Someone just renamed a plain text file to .pdf.\n",
        encoding="utf-8",
    )
    created["fake_spoofed_extension.pdf"] = spoofed_pdf

    unsupported_txt = demos_dir / "unsupported_notes.txt"
    unsupported_txt.write_text(
        "Random plain text notes — unsupported upload format (.txt).\n",
        encoding="utf-8",
    )
    created["unsupported_notes.txt"] = unsupported_txt

    return created


def ensure_all_demo_files(app_config: AppConfig | None = None, force: bool = False) -> dict[str, Any]:
    """Ensure all demo and edge-case test files exist in demos/."""
    cfg = app_config or default_config
    cfg.ensure_directories()
    d = cfg.demos_dir

    pdf_1min = d / "demo_course_plan_1min.pdf"
    docx_1min = d / "demo_course_plan_1min.docx"
    pdf_semester = d / "demo_full_semester_syllabus.pdf"
    docx_semester_2 = d / "demo_full_semester_course2.docx"

    if force or not pdf_1min.exists():
        generate_1min_demo_pdf(pdf_1min)
    if force or not docx_1min.exists():
        generate_1min_demo_docx(docx_1min)
    if force or not pdf_semester.exists():
        generate_full_semester_pdf(pdf_semester)
    if force or not docx_semester_2.exists():
        generate_full_semester_course2_docx(docx_semester_2)

    non_course = d / "invalid_not_a_course_plan.pdf"
    spoofed = d / "fake_spoofed_extension.pdf"
    unsupported = d / "unsupported_notes.txt"
    if force or not (non_course.exists() and spoofed.exists() and unsupported.exists()):
        edge_files = generate_edge_case_files(d)
    else:
        edge_files = {
            "invalid_not_a_course_plan.pdf": non_course,
            "fake_spoofed_extension.pdf": spoofed,
            "unsupported_notes.txt": unsupported,
        }

    return {
        "demo_course_plan_1min.pdf": str(pdf_1min),
        "demo_course_plan_1min.docx": str(docx_1min),
        "demo_full_semester_syllabus.pdf": str(pdf_semester),
        "demo_full_semester_course2.docx": str(docx_semester_2),
        **{k: str(v) for k, v in edge_files.items()},
    }
