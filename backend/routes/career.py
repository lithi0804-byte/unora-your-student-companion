import os
import io
import uuid
import json
import textwrap
import mimetypes
from datetime import datetime, date
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename

from database import get_db

career_bp = Blueprint("career", __name__)

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
CAREER_UPLOAD_ROOT = os.path.join(PROJECT_ROOT, "uploads", "career")

VALID_SKILL_CATEGORIES = {"Technical", "Soft"}
VALID_PROFICIENCIES = {"Beginner", "Intermediate", "Advanced"}
VALID_CERT_STATUSES = {"In Progress", "Completed"}
VALID_PRIORITIES = {"Urgent", "High", "Medium", "Low"}
VALID_GOAL_STATUSES = {"Not Started", "In Progress", "Completed"}
VALID_INTERNSHIP_STATUSES = {
    "Interested",
    "Applied",
    "Interview Scheduled",
    "Selected",
    "Rejected",
}

ALLOWED_CERT_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp"}
ALLOWED_RESUME_EXTENSIONS = {"pdf", "doc", "docx"}
MAX_CAREER_FILE_BYTES = 20 * 1024 * 1024  # 20 MB

SAMPLE_ROADMAPS = {
    "python_developer": {
        "title": "Python Developer Roadmap",
        "category": "Backend & Software",
        "description": "Structured path from Python fundamentals to production Flask web applications and portfolio projects.",
        "steps": [
            ("Python Basics", "Master variables, data types, loops, functions, list comprehensions, and file I/O."),
            ("Object-Oriented Programming", "Learn classes, objects, inheritance, polymorphism, encapsulation, and dunder methods."),
            ("SQL and Databases", "Write SELECT, JOIN, GROUP BY queries, schema design, and SQLite/PostgreSQL integration."),
            ("Flask Development", "Build REST APIs, Blueprints, templates, authentication, and secure file uploads."),
            ("Git and GitHub", "Use branching, pull requests, commit hygiene, and clean README documentation."),
            ("Build Real-World Projects", "Deploy full-stack projects and showcase them in your UNORA Career Portfolio."),
        ],
    },
    "fullstack_developer": {
        "title": "Full Stack Web Developer Roadmap",
        "category": "Web Development",
        "description": "End-to-end roadmap covering modern frontend, backend APIs, databases, and deployment.",
        "steps": [
            ("HTML5 & Semantic Markup", "Build accessible, well-structured web pages and forms."),
            ("Modern CSS & Responsive UI", "Master Flexbox, Grid, animations, and mobile-first layouts."),
            ("JavaScript & DOM/Fetch API", "Handle async/await, REST API integration, state management, and validation."),
            ("Backend & REST APIs", "Design clean endpoints, authentication, and error handling with Flask or Node."),
            ("Database Modeling", "Design normalized relational tables and optimize queries."),
            ("Capstone Portfolio Project", "Ship a complete deployed application with documentation."),
        ],
    },
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_student(conn, student_id):
    if not student_id:
        return None
    try:
        sid = int(student_id)
    except (TypeError, ValueError):
        return None
    return conn.execute(
        "SELECT id, name, email, phone FROM students WHERE id = ?", (sid,)
    ).fetchone()


def _parse_int(val, default=0, min_val=None, max_val=None):
    try:
        num = int(val)
    except (TypeError, ValueError):
        num = default
    if min_val is not None:
        num = max(min_val, num)
    if max_val is not None:
        num = min(max_val, num)
    return num


def _parse_date(val):
    if not val:
        return None
    try:
        return datetime.fromisoformat(str(val)[:10]).date()
    except ValueError:
        return None


def _student_upload_dir(student_id, subfolder):
    path = os.path.join(CAREER_UPLOAD_ROOT, f"student_{int(student_id)}", subfolder)
    os.makedirs(path, exist_ok=True)
    return path


def _safe_upload_path(student_id, subfolder, stored_name):
    base = os.path.abspath(_student_upload_dir(student_id, subfolder))
    target = os.path.abspath(os.path.join(base, stored_name))
    if not target.startswith(base + os.sep):
        raise ValueError("Invalid file path")
    return target


def _save_uploaded_file(file_obj, student_id, subfolder, allowed_exts):
    if not file_obj or not file_obj.filename:
        return None, "No file selected"

    orig_name = secure_filename(file_obj.filename)
    if not orig_name or "." not in orig_name:
        return None, "Invalid filename or missing extension"

    ext = orig_name.rsplit(".", 1)[1].lower()
    if ext not in allowed_exts:
        return None, f"Unsupported file type '.{ext}'. Allowed: {', '.join(sorted(allowed_exts))}"

    file_obj.seek(0, os.SEEK_END)
    size = file_obj.tell()
    file_obj.seek(0)
    if size <= 0:
        return None, "Uploaded file is empty"
    if size > MAX_CAREER_FILE_BYTES:
        return None, "File exceeds 20 MB limit"

    stored_name = f"{uuid.uuid4().hex}_{orig_name}"
    dest = _safe_upload_path(student_id, subfolder, stored_name)
    file_obj.save(dest)

    mime = file_obj.mimetype or mimetypes.guess_type(orig_name)[0] or "application/octet-stream"
    return {
        "original_name": orig_name,
        "stored_name": stored_name,
        "file_ext": ext,
        "mime_type": mime,
        "file_size": size,
    }, None


def _remove_uploaded_file(student_id, subfolder, stored_name):
    if not stored_name:
        return
    try:
        path = _safe_upload_path(student_id, subfolder, stored_name)
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass


def _safe_json_loads(raw, default):
    if not raw:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _compute_career_reminders(conn, student_id):
    today = date.today()
    alerts = []

    # 1. Career Goals approaching / overdue
    goals = conn.execute(
        "SELECT * FROM career_goals WHERE student_id = ? AND status != 'Completed' AND target_date != ''",
        (student_id,),
    ).fetchall()
    for g in goals:
        td = _parse_date(g["target_date"])
        if not td:
            continue
        diff = (td - today).days
        if diff < 0:
            alerts.append({
                "kind": "Career Goal",
                "severity": "overdue",
                "title": f"Goal '{g['title']}' is overdue by {abs(diff)} day(s)",
                "due_date": g["target_date"],
            })
        elif diff <= 7:
            alerts.append({
                "kind": "Career Goal",
                "severity": "upcoming",
                "title": f"Goal '{g['title']}' target date is in {diff} day(s)",
                "due_date": g["target_date"],
            })

    # 2. Roadmap steps approaching / overdue
    steps = conn.execute(
        """
        SELECT rs.*, lr.title AS roadmap_title
        FROM roadmap_steps rs
        JOIN learning_roadmaps lr ON lr.id = rs.roadmap_id
        WHERE rs.student_id = ? AND rs.is_completed = 0 AND rs.target_date != ''
        """,
        (student_id,),
    ).fetchall()
    for s in steps:
        td = _parse_date(s["target_date"])
        if not td:
            continue
        diff = (td - today).days
        if diff < 0:
            alerts.append({
                "kind": "Roadmap Step",
                "severity": "overdue",
                "title": f"[{s['roadmap_title']}] Step '{s['title']}' is overdue by {abs(diff)} day(s)",
                "due_date": s["target_date"],
            })
        elif diff <= 7:
            alerts.append({
                "kind": "Roadmap Step",
                "severity": "upcoming",
                "title": f"[{s['roadmap_title']}] Step '{s['title']}' due in {diff} day(s)",
                "due_date": s["target_date"],
            })

    # 3. Certification expiry approaching / expired
    certs = conn.execute(
        "SELECT * FROM certifications WHERE student_id = ? AND expiry_date != ''",
        (student_id,),
    ).fetchall()
    for c in certs:
        ed = _parse_date(c["expiry_date"])
        if not ed:
            continue
        diff = (ed - today).days
        if diff < 0:
            alerts.append({
                "kind": "Certification Expiry",
                "severity": "overdue",
                "title": f"Certification '{c['name']}' expired {abs(diff)} day(s) ago",
                "due_date": c["expiry_date"],
            })
        elif diff <= 30:
            alerts.append({
                "kind": "Certification Expiry",
                "severity": "upcoming",
                "title": f"Certification '{c['name']}' expires in {diff} day(s)",
                "due_date": c["expiry_date"],
            })

    # 4. Internship interviews approaching
    internships = conn.execute(
        "SELECT * FROM internships WHERE student_id = ? AND status != 'Rejected' AND interview_date != ''",
        (student_id,),
    ).fetchall()
    for it in internships:
        ivd = _parse_date(it["interview_date"])
        if not ivd:
            continue
        diff = (ivd - today).days
        if 0 <= diff <= 7:
            alerts.append({
                "kind": "Internship Interview",
                "severity": "upcoming",
                "title": f"Interview with {it['company']} ({it['role']}) in {diff} day(s)",
                "due_date": it["interview_date"],
            })

    alerts.sort(key=lambda a: (0 if a["severity"] == "overdue" else 1, a["due_date"]))
    return alerts


def _serialize_roadmap(conn, roadmap_row):
    item = dict(roadmap_row)
    steps = conn.execute(
        """
        SELECT * FROM roadmap_steps
        WHERE roadmap_id = ? AND student_id = ?
        ORDER BY sort_order ASC, id ASC
        """,
        (item["id"], item["student_id"]),
    ).fetchall()
    step_list = [dict(s) for s in steps]
    total = len(step_list)
    completed = sum(1 for s in step_list if s["is_completed"] == 1)
    item["steps"] = step_list
    item["total_steps"] = total
    item["completed_steps"] = completed
    item["progress"] = round((completed / total) * 100) if total > 0 else 0
    return item


# ---------------------------------------------------------------------------
# Pure-Python PDF Builder for Resume Export (Zero external dependencies)
# ---------------------------------------------------------------------------

def _pdf_escape(text):
    clean = str(text or "").encode("latin-1", "replace").decode("latin-1")
    return clean.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_resume_pdf_bytes(resume_data):
    """Build a clean, multi-page PDF resume using standard PDF 1.4 Helvetica fonts."""
    page_w, page_h = 612, 792  # US Letter
    margin_x = 50
    top_y = 742
    bottom_y = 52
    max_chars = 88

    lines = []  # list of (text, font, size, color_rgb, extra_gap)

    def add_line(text, font="F1", size=10, color=(0.15, 0.15, 0.2), gap=14):
        lines.append((text, font, size, color, gap))

    def add_wrapped(text, font="F1", size=10, color=(0.2, 0.2, 0.25), gap=13, width=max_chars):
        for para in str(text or "").splitlines():
            wrapped = textwrap.wrap(para, width=width) or [""]
            for wline in wrapped:
                add_line(wline, font=font, size=size, color=color, gap=gap)

    def add_section(title):
        add_line("", gap=6)
        add_line(title.upper(), font="F2", size=11, color=(0.38, 0.2, 0.62), gap=15)
        add_line("_" * 82, font="F1", size=8, color=(0.7, 0.65, 0.8), gap=12)

    profile = resume_data["profile"]
    full_name = profile.get("full_name") or resume_data["student_name"] or "Student"
    add_line(full_name, font="F2", size=20, color=(0.15, 0.1, 0.28), gap=22)
    if profile.get("headline"):
        add_line(profile["headline"], font="F2", size=11, color=(0.4, 0.24, 0.65), gap=15)

    contact_parts = [
        p for p in [
            profile.get("email"),
            profile.get("phone"),
            profile.get("location"),
        ] if p
    ]
    if contact_parts:
        add_line(" | ".join(contact_parts), font="F1", size=9, color=(0.3, 0.3, 0.35), gap=13)

    links_parts = [
        p for p in [
            f"LinkedIn: {profile['linkedin_url']}" if profile.get("linkedin_url") else "",
            f"GitHub: {profile['github_url']}" if profile.get("github_url") else "",
            f"Portfolio: {profile['portfolio_url']}" if profile.get("portfolio_url") else "",
        ] if p
    ]
    if links_parts:
        add_wrapped(" | ".join(links_parts), font="F1", size=9, color=(0.3, 0.3, 0.35), gap=12, width=95)

    if profile.get("summary"):
        add_section("Professional Summary")
        add_wrapped(profile["summary"], font="F1", size=10, gap=13)

    education = profile.get("education", [])
    if education:
        add_section("Education")
        for edu in education:
            head = " - ".join([x for x in [edu.get("degree"), edu.get("institution")] if x])
            meta = " | ".join([x for x in [edu.get("year"), edu.get("score")] if x])
            if head:
                add_line(head, font="F2", size=10, gap=13)
            if meta:
                add_line(meta, font="F1", size=9, color=(0.35, 0.35, 0.4), gap=13)

    tech_skills = [s["name"] for s in resume_data["skills"] if s["category"] == "Technical"]
    soft_skills = [s["name"] for s in resume_data["skills"] if s["category"] == "Soft"]
    if tech_skills or soft_skills:
        add_section("Skills")
        if tech_skills:
            add_wrapped("Technical: " + ", ".join(tech_skills), font="F1", size=10, gap=13)
        if soft_skills:
            add_wrapped("Soft Skills: " + ", ".join(soft_skills), font="F1", size=10, gap=13)

    projects = resume_data["selected_projects"]
    if projects:
        add_section("Projects")
        for proj in projects:
            title_line = proj.get("title", "Project")
            if proj.get("technologies"):
                title_line += f" ({proj['technologies']})"
            add_line(title_line, font="F2", size=10, gap=13)
            if proj.get("description"):
                add_wrapped(proj["description"], font="F1", size=9.5, gap=12)
            if proj.get("github_url"):
                add_line(f"GitHub: {proj['github_url']}", font="F1", size=8.5, color=(0.35, 0.25, 0.55), gap=12)

    experience = profile.get("experience", [])
    if experience:
        add_section("Internship & Experience")
        for exp in experience:
            header = " - ".join([x for x in [exp.get("role"), exp.get("company")] if x])
            if exp.get("duration"):
                header += f" ({exp['duration']})"
            if header:
                add_line(header, font="F2", size=10, gap=13)
            if exp.get("description"):
                add_wrapped(exp["description"], font="F1", size=9.5, gap=12)

    certs = resume_data["certifications"]
    if certs:
        add_section("Certifications")
        for c in certs:
            c_line = c["name"]
            if c.get("issuer"):
                c_line += f" - {c['issuer']}"
            if c.get("issue_date"):
                c_line += f" ({c['issue_date']})"
            add_wrapped(f"- {c_line}", font="F1", size=9.5, gap=12)

    achievements = profile.get("achievements", [])
    if achievements:
        add_section("Achievements")
        for ach in achievements:
            text = ach if isinstance(ach, str) else ach.get("title", "")
            if text:
                add_wrapped(f"- {text}", font="F1", size=9.5, gap=12)

    # Paginate into PDF content streams
    pages_ops = []
    current_ops = []
    y = top_y
    for text, font, size, color, gap in lines:
        if y - gap < bottom_y:
            pages_ops.append("\n".join(current_ops))
            current_ops = []
            y = top_y
        if text:
            r, g, b = color
            current_ops.append(
                f"BT /{font} {size} Tf {r:.2f} {g:.2f} {b:.2f} rg 1 0 0 1 {margin_x} {y} Tm ({_pdf_escape(text)}) Tj ET"
            )
        y -= gap
    if current_ops or not pages_ops:
        pages_ops.append("\n".join(current_ops))

    # Assemble PDF objects
    objects = []
    objects.append("1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj")
    page_ids = []
    content_ids = []
    next_id = 5
    for _ in pages_ops:
        page_ids.append(next_id)
        content_ids.append(next_id + 1)
        next_id += 2

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"2 0 obj << /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >> endobj")
    objects.append("3 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj")
    objects.append("4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >> endobj")

    for pid, cid, stream in zip(page_ids, content_ids, pages_ops):
        objects.append(
            f"{pid} 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_w} {page_h}] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {cid} 0 R >> endobj"
        )
        stream_bytes = stream.encode("latin-1", "replace")
        objects.append(
            f"{cid} 0 obj << /Length {len(stream_bytes)} >> stream\n{stream}\nendstream endobj"
        )

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj.encode("latin-1", "replace") + b"\n")

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("latin-1"))

    buf.write(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode("latin-1")
    )
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# Overview & Reminders
# ---------------------------------------------------------------------------

@career_bp.route("/career/overview", methods=["GET"])
def career_overview():
    student_id = request.args.get("student_id")
    conn = get_db()
    student = _get_student(conn, student_id)
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    sid = student["id"]

    skill_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_skills,
            COALESCE(AVG(progress), 0) AS avg_progress,
            COALESCE(SUM(CASE WHEN category = 'Technical' THEN 1 ELSE 0 END), 0) AS technical_count,
            COALESCE(SUM(CASE WHEN category = 'Soft' THEN 1 ELSE 0 END), 0) AS soft_count
        FROM career_skills WHERE student_id = ?
        """,
        (sid,),
    ).fetchone()

    cert_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_certs,
            COALESCE(SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_certs
        FROM certifications WHERE student_id = ?
        """,
        (sid,),
    ).fetchone()

    goal_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_goals,
            COALESCE(SUM(CASE WHEN status != 'Completed' THEN 1 ELSE 0 END), 0) AS active_goals,
            COALESCE(SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_goals,
            COALESCE(AVG(progress), 0) AS avg_goal_progress
        FROM career_goals WHERE student_id = ?
        """,
        (sid,),
    ).fetchone()

    roadmap_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM learning_roadmaps WHERE student_id = ?", (sid,)
    ).fetchone()["cnt"]

    step_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_steps,
            COALESCE(SUM(CASE WHEN is_completed = 1 THEN 1 ELSE 0 END), 0) AS completed_steps
        FROM roadmap_steps WHERE student_id = ?
        """,
        (sid,),
    ).fetchone()

    intern_row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_internships,
            COALESCE(SUM(CASE WHEN status = 'Interview Scheduled' THEN 1 ELSE 0 END), 0) AS interviews_scheduled,
            COALESCE(SUM(CASE WHEN status = 'Selected' THEN 1 ELSE 0 END), 0) AS selected_count
        FROM internships WHERE student_id = ?
        """,
        (sid,),
    ).fetchone()

    total_steps = step_row["total_steps"]
    completed_steps = step_row["completed_steps"]
    roadmap_progress = round((completed_steps / total_steps) * 100) if total_steps > 0 else 0

    avg_skill_progress = round(skill_row["avg_progress"]) if skill_row["total_skills"] > 0 else 0
    cert_progress = (
        round((cert_row["completed_certs"] / cert_row["total_certs"]) * 100)
        if cert_row["total_certs"] > 0 else 0
    )
    goal_progress = round(goal_row["avg_goal_progress"]) if goal_row["total_goals"] > 0 else 0

    # Overall preparation progress averages active pillars (or 0 if nothing added yet)
    pillar_scores = []
    if skill_row["total_skills"] > 0:
        pillar_scores.append(avg_skill_progress)
    if cert_row["total_certs"] > 0:
        pillar_scores.append(cert_progress)
    if goal_row["total_goals"] > 0:
        pillar_scores.append(goal_progress)
    if total_steps > 0:
        pillar_scores.append(roadmap_progress)

    overall_progress = round(sum(pillar_scores) / len(pillar_scores)) if pillar_scores else 0
    reminders = _compute_career_reminders(conn, sid)
    conn.close()

    return jsonify({
        "student_name": student["name"],
        "total_skills": skill_row["total_skills"],
        "technical_skills": skill_row["technical_count"],
        "soft_skills": skill_row["soft_count"],
        "avg_skill_progress": avg_skill_progress,
        "certifications_total": cert_row["total_certs"],
        "certifications_completed": cert_row["completed_certs"],
        "active_goals": goal_row["active_goals"],
        "completed_goals": goal_row["completed_goals"],
        "total_goals": goal_row["total_goals"],
        "roadmap_count": roadmap_count,
        "total_steps": total_steps,
        "completed_steps": completed_steps,
        "roadmap_progress": roadmap_progress,
        "internship_applications": intern_row["total_internships"],
        "interviews_scheduled": intern_row["interviews_scheduled"],
        "internships_selected": intern_row["selected_count"],
        "overall_progress": overall_progress,
        "reminders": reminders,
    }), 200


# ---------------------------------------------------------------------------
# Skills CRUD
# ---------------------------------------------------------------------------

@career_bp.route("/career/skills", methods=["GET", "POST"])
def skills_collection():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        rows = conn.execute(
            "SELECT * FROM career_skills WHERE student_id = ? ORDER BY category ASC, progress DESC, id DESC",
            (student["id"],),
        ).fetchall()
        conn.close()
        return jsonify({"skills": [dict(r) for r in rows]}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    name = (data.get("name") or "").strip()
    if not name:
        conn.close()
        return jsonify({"message": "Skill name is required"}), 400

    category = data.get("category", "Technical")
    if category not in VALID_SKILL_CATEGORIES:
        category = "Technical"

    proficiency = data.get("proficiency", "Beginner")
    if proficiency not in VALID_PROFICIENCIES:
        proficiency = "Beginner"

    progress = _parse_int(data.get("progress"), default=0, min_val=0, max_val=100)

    cur = conn.execute(
        """
        INSERT INTO career_skills (student_id, category, name, proficiency, progress)
        VALUES (?, ?, ?, ?, ?)
        """,
        (student["id"], category, name, proficiency, progress),
    )
    conn.commit()
    created = conn.execute("SELECT * FROM career_skills WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return jsonify({"message": "Skill added", "skill": dict(created)}), 201


@career_bp.route("/career/skills/<int:skill_id>", methods=["PUT", "DELETE"])
def skill_item(skill_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM career_skills WHERE id = ? AND student_id = ?",
            (skill_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Skill not found"}), 404
        conn.execute("DELETE FROM career_skills WHERE id = ? AND student_id = ?", (skill_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Skill deleted"}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    existing = conn.execute(
        "SELECT * FROM career_skills WHERE id = ? AND student_id = ?",
        (skill_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Skill not found"}), 404

    name = (data.get("name") if "name" in data else existing["name"]).strip()
    if not name:
        conn.close()
        return jsonify({"message": "Skill name is required"}), 400

    category = data.get("category", existing["category"])
    if category not in VALID_SKILL_CATEGORIES:
        category = existing["category"]

    proficiency = data.get("proficiency", existing["proficiency"])
    if proficiency not in VALID_PROFICIENCIES:
        proficiency = existing["proficiency"]

    progress = (
        _parse_int(data.get("progress"), default=existing["progress"], min_val=0, max_val=100)
        if "progress" in data else existing["progress"]
    )

    conn.execute(
        """
        UPDATE career_skills
        SET category = ?, name = ?, proficiency = ?, progress = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (category, name, proficiency, progress, skill_id, student["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM career_skills WHERE id = ?", (skill_id,)).fetchone()
    conn.close()
    return jsonify({"message": "Skill updated", "skill": dict(updated)}), 200


# ---------------------------------------------------------------------------
# Certifications CRUD & Secure File Upload/Download
# ---------------------------------------------------------------------------

@career_bp.route("/career/certifications", methods=["GET", "POST"])
def certifications_collection():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        rows = conn.execute(
            "SELECT * FROM certifications WHERE student_id = ? ORDER BY created_at DESC, id DESC",
            (student["id"],),
        ).fetchall()
        conn.close()
        return jsonify({"certifications": [dict(r) for r in rows]}), 200

    # POST supports multipart/form-data or JSON
    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        file_obj = request.files.get("file")
    else:
        data = request.get_json() or {}
        file_obj = None

    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    name = (data.get("name") or "").strip()
    issuer = (data.get("issuer") or "").strip()
    if not name or not issuer:
        conn.close()
        return jsonify({"message": "Certification name and issuing organization are required"}), 400

    issue_date = (data.get("issue_date") or "").strip()
    expiry_date = (data.get("expiry_date") or "").strip()
    credential_url = (data.get("credential_url") or "").strip()
    status = data.get("status", "In Progress")
    if status not in VALID_CERT_STATUSES:
        status = "In Progress"

    file_meta = {
        "original_name": "",
        "stored_name": "",
        "file_ext": "",
        "mime_type": "",
        "file_size": 0,
    }
    if file_obj and file_obj.filename:
        saved, err = _save_uploaded_file(file_obj, student["id"], "certs", ALLOWED_CERT_EXTENSIONS)
        if err:
            conn.close()
            return jsonify({"message": err}), 400
        file_meta = saved

    cur = conn.execute(
        """
        INSERT INTO certifications (
            student_id, name, issuer, issue_date, expiry_date, credential_url,
            status, original_name, stored_name, file_ext, mime_type, file_size
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            student["id"], name, issuer, issue_date, expiry_date, credential_url, status,
            file_meta["original_name"], file_meta["stored_name"],
            file_meta["file_ext"], file_meta["mime_type"], file_meta["file_size"],
        ),
    )
    conn.commit()
    created = conn.execute("SELECT * FROM certifications WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return jsonify({"message": "Certification saved", "certification": dict(created)}), 201


@career_bp.route("/career/certifications/<int:cert_id>", methods=["PUT", "DELETE"])
def certification_item(cert_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM certifications WHERE id = ? AND student_id = ?",
            (cert_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Certification not found"}), 404
        _remove_uploaded_file(student["id"], "certs", existing["stored_name"])
        conn.execute("DELETE FROM certifications WHERE id = ? AND student_id = ?", (cert_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Certification deleted"}), 200

    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        file_obj = request.files.get("file")
    else:
        data = request.get_json() or {}
        file_obj = None

    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    existing = conn.execute(
        "SELECT * FROM certifications WHERE id = ? AND student_id = ?",
        (cert_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Certification not found"}), 404

    name = (data.get("name") if "name" in data else existing["name"]).strip()
    issuer = (data.get("issuer") if "issuer" in data else existing["issuer"]).strip()
    if not name or not issuer:
        conn.close()
        return jsonify({"message": "Certification name and issuing organization are required"}), 400

    issue_date = (data.get("issue_date") if "issue_date" in data else existing["issue_date"]).strip()
    expiry_date = (data.get("expiry_date") if "expiry_date" in data else existing["expiry_date"]).strip()
    credential_url = (data.get("credential_url") if "credential_url" in data else existing["credential_url"]).strip()
    status = data.get("status", existing["status"])
    if status not in VALID_CERT_STATUSES:
        status = existing["status"]

    file_meta = {
        "original_name": existing["original_name"],
        "stored_name": existing["stored_name"],
        "file_ext": existing["file_ext"],
        "mime_type": existing["mime_type"],
        "file_size": existing["file_size"],
    }
    if file_obj and file_obj.filename:
        saved, err = _save_uploaded_file(file_obj, student["id"], "certs", ALLOWED_CERT_EXTENSIONS)
        if err:
            conn.close()
            return jsonify({"message": err}), 400
        _remove_uploaded_file(student["id"], "certs", existing["stored_name"])
        file_meta = saved

    expiry_changed = expiry_date != existing["expiry_date"]
    expiry_rem = 0 if expiry_changed else existing["expiry_reminder_sent"]

    conn.execute(
        """
        UPDATE certifications
        SET name = ?, issuer = ?, issue_date = ?, expiry_date = ?, credential_url = ?,
            status = ?, original_name = ?, stored_name = ?, file_ext = ?,
            mime_type = ?, file_size = ?, expiry_reminder_sent = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (
            name, issuer, issue_date, expiry_date, credential_url, status,
            file_meta["original_name"], file_meta["stored_name"], file_meta["file_ext"],
            file_meta["mime_type"], file_meta["file_size"], expiry_rem, cert_id, student["id"],
        ),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM certifications WHERE id = ?", (cert_id,)).fetchone()
    conn.close()
    return jsonify({"message": "Certification updated", "certification": dict(updated)}), 200


@career_bp.route("/career/certifications/<int:cert_id>/file", methods=["GET"])
def certification_file(cert_id):
    conn = get_db()
    student = _get_student(conn, request.args.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    cert = conn.execute(
        "SELECT * FROM certifications WHERE id = ? AND student_id = ?",
        (cert_id, student["id"]),
    ).fetchone()
    conn.close()

    if not cert or not cert["stored_name"]:
        return jsonify({"message": "Certificate file not found"}), 404

    try:
        path = _safe_upload_path(student["id"], "certs", cert["stored_name"])
    except ValueError:
        return jsonify({"message": "Invalid file path"}), 400

    if not os.path.exists(path):
        return jsonify({"message": "File missing on disk"}), 404

    as_attachment = request.args.get("download") == "1"
    return send_file(
        path,
        mimetype=cert["mime_type"] or "application/octet-stream",
        as_attachment=as_attachment,
        download_name=cert["original_name"] or "certificate",
    )


# ---------------------------------------------------------------------------
# Career Goals CRUD
# ---------------------------------------------------------------------------

@career_bp.route("/career/goals", methods=["GET", "POST"])
def goals_collection():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        rows = conn.execute(
            "SELECT * FROM career_goals WHERE student_id = ? ORDER BY created_at DESC, id DESC",
            (student["id"],),
        ).fetchall()
        conn.close()
        return jsonify({"goals": [dict(r) for r in rows]}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    title = (data.get("title") or "").strip()
    if not title:
        conn.close()
        return jsonify({"message": "Goal title is required"}), 400

    description = (data.get("description") or "").strip()
    target_date = (data.get("target_date") or "").strip()
    priority = data.get("priority", "Medium")
    if priority not in VALID_PRIORITIES:
        priority = "Medium"

    progress = _parse_int(data.get("progress"), default=0, min_val=0, max_val=100)
    status = data.get("status", "Not Started")
    if status not in VALID_GOAL_STATUSES:
        status = "Not Started"
    if status == "Completed":
        progress = 100
    elif progress == 100:
        status = "Completed"

    cur = conn.execute(
        """
        INSERT INTO career_goals (student_id, title, description, target_date, priority, progress, status)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (student["id"], title, description, target_date, priority, progress, status),
    )
    conn.commit()
    created = conn.execute("SELECT * FROM career_goals WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return jsonify({"message": "Career goal added", "goal": dict(created)}), 201


@career_bp.route("/career/goals/<int:goal_id>", methods=["PUT", "DELETE"])
def goal_item(goal_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM career_goals WHERE id = ? AND student_id = ?",
            (goal_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Career goal not found"}), 404
        conn.execute("DELETE FROM career_goals WHERE id = ? AND student_id = ?", (goal_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Career goal deleted"}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    existing = conn.execute(
        "SELECT * FROM career_goals WHERE id = ? AND student_id = ?",
        (goal_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Career goal not found"}), 404

    title = (data.get("title") if "title" in data else existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Goal title is required"}), 400

    description = (data.get("description") if "description" in data else existing["description"]).strip()
    target_date = (data.get("target_date") if "target_date" in data else existing["target_date"]).strip()
    priority = data.get("priority", existing["priority"])
    if priority not in VALID_PRIORITIES:
        priority = existing["priority"]

    progress = (
        _parse_int(data.get("progress"), default=existing["progress"], min_val=0, max_val=100)
        if "progress" in data else existing["progress"]
    )
    status = data.get("status", existing["status"])
    if status not in VALID_GOAL_STATUSES:
        status = existing["status"]

    if "status" in data and status == "Completed":
        progress = 100
    elif "progress" in data and progress == 100:
        status = "Completed"
    elif "progress" in data and 0 < progress < 100 and status == "Not Started":
        status = "In Progress"

    rem_sent = 0 if target_date != existing["target_date"] else existing["reminder_sent"]

    conn.execute(
        """
        UPDATE career_goals
        SET title = ?, description = ?, target_date = ?, priority = ?,
            progress = ?, status = ?, reminder_sent = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (title, description, target_date, priority, progress, status, rem_sent, goal_id, student["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM career_goals WHERE id = ?", (goal_id,)).fetchone()
    conn.close()
    return jsonify({"message": "Career goal updated", "goal": dict(updated)}), 200


# ---------------------------------------------------------------------------
# Learning Roadmaps & Steps CRUD
# ---------------------------------------------------------------------------

@career_bp.route("/career/roadmaps", methods=["GET", "POST"])
def roadmaps_collection():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        rows = conn.execute(
            "SELECT * FROM learning_roadmaps WHERE student_id = ? ORDER BY created_at DESC, id DESC",
            (student["id"],),
        ).fetchall()
        roadmaps = [_serialize_roadmap(conn, r) for r in rows]
        conn.close()
        return jsonify({"roadmaps": roadmaps}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    title = (data.get("title") or "").strip()
    if not title:
        conn.close()
        return jsonify({"message": "Roadmap title is required"}), 400

    description = (data.get("description") or "").strip()
    category = (data.get("category") or "General").strip()

    cur = conn.execute(
        "INSERT INTO learning_roadmaps (student_id, title, description, category) VALUES (?, ?, ?, ?)",
        (student["id"], title, description, category),
    )
    roadmap_id = cur.lastrowid

    # Optional initial steps
    for idx, step in enumerate(data.get("steps") or []):
        stitle = (step.get("title") or "").strip() if isinstance(step, dict) else str(step).strip()
        if not stitle:
            continue
        sdesc = (step.get("description") or "").strip() if isinstance(step, dict) else ""
        sdate = (step.get("target_date") or "").strip() if isinstance(step, dict) else ""
        conn.execute(
            """
            INSERT INTO roadmap_steps (roadmap_id, student_id, title, description, target_date, sort_order)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (roadmap_id, student["id"], stitle, sdesc, sdate, idx),
        )

    conn.commit()
    created = conn.execute("SELECT * FROM learning_roadmaps WHERE id = ?", (roadmap_id,)).fetchone()
    payload = _serialize_roadmap(conn, created)
    conn.close()
    return jsonify({"message": "Roadmap created", "roadmap": payload}), 201


@career_bp.route("/career/roadmaps/sample", methods=["POST"])
def create_sample_roadmap():
    data = request.get_json() or {}
    conn = get_db()
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    template_key = data.get("template", "python_developer")
    template = SAMPLE_ROADMAPS.get(template_key, SAMPLE_ROADMAPS["python_developer"])

    cur = conn.execute(
        "INSERT INTO learning_roadmaps (student_id, title, description, category) VALUES (?, ?, ?, ?)",
        (student["id"], template["title"], template["description"], template["category"]),
    )
    roadmap_id = cur.lastrowid
    for idx, (stitle, sdesc) in enumerate(template["steps"]):
        conn.execute(
            """
            INSERT INTO roadmap_steps (roadmap_id, student_id, title, description, sort_order)
            VALUES (?, ?, ?, ?, ?)
            """,
            (roadmap_id, student["id"], stitle, sdesc, idx),
        )

    conn.commit()
    created = conn.execute("SELECT * FROM learning_roadmaps WHERE id = ?", (roadmap_id,)).fetchone()
    payload = _serialize_roadmap(conn, created)
    conn.close()
    return jsonify({"message": f"Loaded '{template['title']}'", "roadmap": payload}), 201


@career_bp.route("/career/roadmaps/<int:roadmap_id>", methods=["PUT", "DELETE"])
def roadmap_item(roadmap_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM learning_roadmaps WHERE id = ? AND student_id = ?",
            (roadmap_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Roadmap not found"}), 404
        conn.execute("DELETE FROM learning_roadmaps WHERE id = ? AND student_id = ?", (roadmap_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Roadmap deleted"}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401
    existing = conn.execute(
        "SELECT * FROM learning_roadmaps WHERE id = ? AND student_id = ?",
        (roadmap_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Roadmap not found"}), 404

    title = (data.get("title") if "title" in data else existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Roadmap title is required"}), 400
    description = (data.get("description") if "description" in data else existing["description"]).strip()
    category = (data.get("category") if "category" in data else existing["category"]).strip()

    conn.execute(
        """
        UPDATE learning_roadmaps
        SET title = ?, description = ?, category = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (title, description, category, roadmap_id, student["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM learning_roadmaps WHERE id = ?", (roadmap_id,)).fetchone()
    payload = _serialize_roadmap(conn, updated)
    conn.close()
    return jsonify({"message": "Roadmap updated", "roadmap": payload}), 200


@career_bp.route("/career/roadmaps/<int:roadmap_id>/steps", methods=["POST"])
def add_roadmap_step(roadmap_id):
    data = request.get_json() or {}
    conn = get_db()
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    roadmap = conn.execute(
        "SELECT * FROM learning_roadmaps WHERE id = ? AND student_id = ?",
        (roadmap_id, student["id"]),
    ).fetchone()
    if not roadmap:
        conn.close()
        return jsonify({"message": "Roadmap not found"}), 404

    title = (data.get("title") or "").strip()
    if not title:
        conn.close()
        return jsonify({"message": "Step title is required"}), 400

    description = (data.get("description") or "").strip()
    target_date = (data.get("target_date") or "").strip()
    max_order = conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) AS m FROM roadmap_steps WHERE roadmap_id = ?",
        (roadmap_id,),
    ).fetchone()["m"]

    cur = conn.execute(
        """
        INSERT INTO roadmap_steps (roadmap_id, student_id, title, description, target_date, sort_order)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (roadmap_id, student["id"], title, description, target_date, max_order + 1),
    )
    conn.commit()
    created = conn.execute("SELECT * FROM roadmap_steps WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return jsonify({"message": "Step added", "step": dict(created)}), 201


@career_bp.route("/career/roadmap-steps/<int:step_id>", methods=["PUT", "DELETE"])
def roadmap_step_item(step_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM roadmap_steps WHERE id = ? AND student_id = ?",
            (step_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Step not found"}), 404
        conn.execute("DELETE FROM roadmap_steps WHERE id = ? AND student_id = ?", (step_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Step deleted"}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    existing = conn.execute(
        "SELECT * FROM roadmap_steps WHERE id = ? AND student_id = ?",
        (step_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Step not found"}), 404

    title = (data.get("title") if "title" in data else existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Step title is required"}), 400
    description = (data.get("description") if "description" in data else existing["description"]).strip()
    target_date = (data.get("target_date") if "target_date" in data else existing["target_date"]).strip()
    is_completed = (
        1 if bool(data.get("is_completed")) else 0
        if "is_completed" in data else existing["is_completed"]
    )
    rem_sent = 0 if target_date != existing["target_date"] else existing["reminder_sent"]

    conn.execute(
        """
        UPDATE roadmap_steps
        SET title = ?, description = ?, target_date = ?, is_completed = ?,
            reminder_sent = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (title, description, target_date, is_completed, rem_sent, step_id, student["id"]),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM roadmap_steps WHERE id = ?", (step_id,)).fetchone()
    conn.close()
    return jsonify({"message": "Step updated", "step": dict(updated)}), 200


# ---------------------------------------------------------------------------
# Internship Tracker CRUD
# ---------------------------------------------------------------------------

@career_bp.route("/career/internships", methods=["GET", "POST"])
def internships_collection():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        rows = conn.execute(
            "SELECT * FROM internships WHERE student_id = ? ORDER BY created_at DESC, id DESC",
            (student["id"],),
        ).fetchall()
        conn.close()
        return jsonify({"internships": [dict(r) for r in rows]}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    company = (data.get("company") or "").strip()
    role = (data.get("role") or "").strip()
    if not company or not role:
        conn.close()
        return jsonify({"message": "Company name and internship role are required"}), 400

    application_date = (data.get("application_date") or "").strip()
    application_url = (data.get("application_url") or "").strip()
    notes = (data.get("notes") or "").strip()
    interview_date = (data.get("interview_date") or "").strip()
    status = data.get("status", "Interested")
    if status not in VALID_INTERNSHIP_STATUSES:
        status = "Interested"

    cur = conn.execute(
        """
        INSERT INTO internships (
            student_id, company, role, application_date, application_url, notes, interview_date, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (student["id"], company, role, application_date, application_url, notes, interview_date, status),
    )
    conn.commit()
    created = conn.execute("SELECT * FROM internships WHERE id = ?", (cur.lastrowid,)).fetchone()
    conn.close()
    return jsonify({"message": "Internship added", "internship": dict(created)}), 201


@career_bp.route("/career/internships/<int:internship_id>", methods=["PUT", "DELETE"])
def internship_item(internship_id):
    conn = get_db()
    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        existing = conn.execute(
            "SELECT * FROM internships WHERE id = ? AND student_id = ?",
            (internship_id, student["id"]),
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({"message": "Internship not found"}), 404
        conn.execute("DELETE FROM internships WHERE id = ? AND student_id = ?", (internship_id, student["id"]))
        conn.commit()
        conn.close()
        return jsonify({"message": "Internship deleted"}), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    existing = conn.execute(
        "SELECT * FROM internships WHERE id = ? AND student_id = ?",
        (internship_id, student["id"]),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Internship not found"}), 404

    company = (data.get("company") if "company" in data else existing["company"]).strip()
    role = (data.get("role") if "role" in data else existing["role"]).strip()
    if not company or not role:
        conn.close()
        return jsonify({"message": "Company name and internship role are required"}), 400

    application_date = (data.get("application_date") if "application_date" in data else existing["application_date"]).strip()
    application_url = (data.get("application_url") if "application_url" in data else existing["application_url"]).strip()
    notes = (data.get("notes") if "notes" in data else existing["notes"]).strip()
    interview_date = (data.get("interview_date") if "interview_date" in data else existing["interview_date"]).strip()
    status = data.get("status", existing["status"])
    if status not in VALID_INTERNSHIP_STATUSES:
        status = existing["status"]

    rem_sent = 0 if interview_date != existing["interview_date"] else existing["reminder_sent"]

    conn.execute(
        """
        UPDATE internships
        SET company = ?, role = ?, application_date = ?, application_url = ?, notes = ?,
            interview_date = ?, status = ?, reminder_sent = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (
            company, role, application_date, application_url, notes,
            interview_date, status, rem_sent, internship_id, student["id"],
        ),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM internships WHERE id = ?", (internship_id,)).fetchone()
    conn.close()
    return jsonify({"message": "Internship updated", "internship": dict(updated)}), 200


# ---------------------------------------------------------------------------
# Career Profile, Resume & Portfolio (Connected to UNORA Project Tracker)
# ---------------------------------------------------------------------------

def _load_full_resume_bundle(conn, student):
    sid = student["id"]
    row = conn.execute("SELECT * FROM career_profile WHERE student_id = ?", (sid,)).fetchone()
    if not row:
        conn.execute(
            """
            INSERT INTO career_profile (student_id, full_name, email, phone)
            VALUES (?, ?, ?, ?)
            """,
            (sid, student["name"], student["email"], student["phone"]),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM career_profile WHERE student_id = ?", (sid,)).fetchone()

    profile = dict(row)
    profile["education"] = _safe_json_loads(profile.pop("education_json", "[]"), [])
    profile["achievements"] = _safe_json_loads(profile.pop("achievements_json", "[]"), [])
    profile["experience"] = _safe_json_loads(profile.pop("experience_json", "[]"), [])
    selected_ids = _safe_json_loads(profile.pop("selected_project_ids_json", "[]"), [])
    profile["selected_project_ids"] = [int(x) for x in selected_ids if str(x).isdigit()]

    skills = [
        dict(r) for r in conn.execute(
            "SELECT * FROM career_skills WHERE student_id = ? ORDER BY category ASC, progress DESC",
            (sid,),
        ).fetchall()
    ]
    certifications = [
        dict(r) for r in conn.execute(
            "SELECT * FROM certifications WHERE student_id = ? ORDER BY status ASC, created_at DESC",
            (sid,),
        ).fetchall()
    ]
    tracker_projects = [
        dict(r) for r in conn.execute(
            """
            SELECT id, title, description, category, technologies, github_url, status, due_date
            FROM projects WHERE student_id = ?
            ORDER BY CASE WHEN status = 'Completed' THEN 0 ELSE 1 END, updated_at DESC
            """,
            (sid,),
        ).fetchall()
    ]

    selected_id_set = set(profile["selected_project_ids"])
    selected_projects = [p for p in tracker_projects if p["id"] in selected_id_set]

    return {
        "student_name": student["name"],
        "profile": profile,
        "skills": skills,
        "certifications": certifications,
        "tracker_projects": tracker_projects,
        "selected_projects": selected_projects,
    }


@career_bp.route("/career/profile", methods=["GET", "PUT"])
def career_profile():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        bundle = _load_full_resume_bundle(conn, student)
        conn.close()
        return jsonify(bundle), 200

    data = request.get_json() or {}
    student = _get_student(conn, data.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    sid = student["id"]
    # Ensure profile row exists
    _load_full_resume_bundle(conn, student)

    # Validate selected project IDs belong to this student
    raw_proj_ids = data.get("selected_project_ids") or []
    valid_proj_ids = []
    if raw_proj_ids:
        owned_rows = conn.execute(
            "SELECT id FROM projects WHERE student_id = ?", (sid,)
        ).fetchall()
        owned_set = {r["id"] for r in owned_rows}
        valid_proj_ids = [int(pid) for pid in raw_proj_ids if str(pid).isdigit() and int(pid) in owned_set]

    conn.execute(
        """
        UPDATE career_profile
        SET full_name = ?, headline = ?, email = ?, phone = ?, location = ?,
            linkedin_url = ?, github_url = ?, portfolio_url = ?, summary = ?,
            education_json = ?, achievements_json = ?, experience_json = ?,
            selected_project_ids_json = ?, updated_at = CURRENT_TIMESTAMP
        WHERE student_id = ?
        """,
        (
            (data.get("full_name") or student["name"]).strip(),
            (data.get("headline") or "").strip(),
            (data.get("email") or "").strip(),
            (data.get("phone") or "").strip(),
            (data.get("location") or "").strip(),
            (data.get("linkedin_url") or "").strip(),
            (data.get("github_url") or "").strip(),
            (data.get("portfolio_url") or "").strip(),
            (data.get("summary") or "").strip(),
            json.dumps(data.get("education") or []),
            json.dumps(data.get("achievements") or []),
            json.dumps(data.get("experience") or []),
            json.dumps(valid_proj_ids),
            sid,
        ),
    )
    conn.commit()
    bundle = _load_full_resume_bundle(conn, student)
    conn.close()
    return jsonify({"message": "Career profile saved", **bundle}), 200


@career_bp.route("/career/profile/resume-file", methods=["GET", "POST", "DELETE"])
def career_resume_file():
    conn = get_db()
    if request.method == "GET":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        row = conn.execute(
            "SELECT * FROM career_profile WHERE student_id = ?", (student["id"],)
        ).fetchone()
        conn.close()
        if not row or not row["resume_stored_name"]:
            return jsonify({"message": "No uploaded resume found"}), 404
        try:
            path = _safe_upload_path(student["id"], "resumes", row["resume_stored_name"])
        except ValueError:
            return jsonify({"message": "Invalid file path"}), 400
        if not os.path.exists(path):
            return jsonify({"message": "Resume file missing on disk"}), 404
        return send_file(
            path,
            mimetype=row["resume_mime_type"] or "application/pdf",
            as_attachment=request.args.get("download") == "1",
            download_name=row["resume_original_name"] or "resume.pdf",
        )

    if request.method == "DELETE":
        student = _get_student(conn, request.args.get("student_id"))
        if not student:
            conn.close()
            return jsonify({"message": "Unauthorized or invalid student"}), 401
        row = conn.execute(
            "SELECT * FROM career_profile WHERE student_id = ?", (student["id"],)
        ).fetchone()
        if row and row["resume_stored_name"]:
            _remove_uploaded_file(student["id"], "resumes", row["resume_stored_name"])
            conn.execute(
                """
                UPDATE career_profile
                SET resume_original_name = '', resume_stored_name = '', resume_file_ext = '',
                    resume_mime_type = '', resume_file_size = 0, updated_at = CURRENT_TIMESTAMP
                WHERE student_id = ?
                """,
                (student["id"],),
            )
            conn.commit()
        conn.close()
        return jsonify({"message": "Uploaded resume removed"}), 200

    # POST
    student = _get_student(conn, request.form.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401
    _load_full_resume_bundle(conn, student)
    file_obj = request.files.get("file")
    saved, err = _save_uploaded_file(file_obj, student["id"], "resumes", ALLOWED_RESUME_EXTENSIONS)
    if err:
        conn.close()
        return jsonify({"message": err}), 400

    old = conn.execute(
        "SELECT resume_stored_name FROM career_profile WHERE student_id = ?", (student["id"],)
    ).fetchone()
    if old and old["resume_stored_name"]:
        _remove_uploaded_file(student["id"], "resumes", old["resume_stored_name"])

    conn.execute(
        """
        UPDATE career_profile
        SET resume_original_name = ?, resume_stored_name = ?, resume_file_ext = ?,
            resume_mime_type = ?, resume_file_size = ?, updated_at = CURRENT_TIMESTAMP
        WHERE student_id = ?
        """,
        (
            saved["original_name"], saved["stored_name"], saved["file_ext"],
            saved["mime_type"], saved["file_size"], student["id"],
        ),
    )
    conn.commit()
    conn.close()
    return jsonify({"message": "Resume uploaded", "file": saved}), 200


@career_bp.route("/career/resume/pdf", methods=["GET"])
def export_resume_pdf():
    conn = get_db()
    student = _get_student(conn, request.args.get("student_id"))
    if not student:
        conn.close()
        return jsonify({"message": "Unauthorized or invalid student"}), 401

    bundle = _load_full_resume_bundle(conn, student)
    conn.close()

    pdf_buf = _build_resume_pdf_bytes(bundle)
    safe_name = secure_filename(bundle["profile"].get("full_name") or student["name"] or "UNORA_Resume")
    return send_file(
        pdf_buf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{safe_name}_Resume.pdf",
    )
