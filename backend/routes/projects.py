import os
import uuid
import json
import shutil
import mimetypes
from datetime import datetime, date
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename
from database import get_db

projects_bp = Blueprint("projects", __name__)

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
UPLOAD_ROOT = os.path.join(PROJECT_ROOT, "uploads", "projects")

VALID_CATEGORIES = {"College Project", "Coding Project", "Personal Project", "Capstone"}
VALID_PROJECT_STATUSES = {"Not Started", "In Progress", "On Hold", "Completed"}
VALID_MILESTONE_STATUSES = {"Pending", "In Progress", "Completed"}
VALID_TASK_STATUSES = {"Pending", "In Progress", "Completed"}
VALID_TASK_PRIORITIES = {"Urgent", "High", "Medium", "Low"}
VALID_ISSUE_STATUSES = {"Open", "Working on it", "Resolved"}
ALLOWED_FILE_EXTENSIONS = {
    "zip", "pdf", "docx", "pptx", "txt", "jpg", "jpeg", "png", "md", "py", "js", "html", "css", "sql"
}
MAX_PROJECT_FILE_BYTES = 50 * 1024 * 1024  # 50 MB


def _ensure_student(conn, student_id):
    if not student_id:
        return False
    row = conn.execute("SELECT id FROM students WHERE id = ?", (student_id,)).fetchone()
    return row is not None


def _get_student_project(conn, project_id, student_id):
    return conn.execute(
        "SELECT * FROM projects WHERE id = ? AND student_id = ?",
        (project_id, student_id),
    ).fetchone()


def _touch_project(conn, project_id, student_id):
    conn.execute(
        "UPDATE projects SET updated_at = CURRENT_TIMESTAMP WHERE id = ? AND student_id = ?",
        (project_id, student_id),
    )


def _project_upload_dir(student_id, project_id):
    path = os.path.join(UPLOAD_ROOT, f"student_{int(student_id)}", f"project_{int(project_id)}")
    os.makedirs(path, exist_ok=True)
    return path


def _safe_project_file_path(student_id, project_id, stored_name):
    base = os.path.abspath(_project_upload_dir(student_id, project_id))
    target = os.path.abspath(os.path.join(base, stored_name))
    if not target.startswith(base + os.sep):
        raise ValueError("Invalid file path")
    return target


def _serialize_project(conn, project_row):
    item = dict(project_row)
    pid = item["id"]
    sid = item["student_id"]

    task_stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_tasks,
            COALESCE(SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_tasks
        FROM project_tasks
        WHERE project_id = ? AND student_id = ?
        """,
        (pid, sid),
    ).fetchone()

    milestone_stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_milestones,
            COALESCE(SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_milestones
        FROM project_milestones
        WHERE project_id = ? AND student_id = ?
        """,
        (pid, sid),
    ).fetchone()

    issue_open = conn.execute(
        "SELECT COUNT(*) AS cnt FROM project_issues WHERE project_id = ? AND student_id = ? AND status != 'Resolved'",
        (pid, sid),
    ).fetchone()["cnt"]

    file_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM project_files WHERE project_id = ? AND student_id = ?",
        (pid, sid),
    ).fetchone()["cnt"]

    total_t = task_stats["total_tasks"]
    comp_t = task_stats["completed_tasks"]
    progress = round((comp_t / total_t) * 100) if total_t > 0 else (100 if item["status"] == "Completed" else 0)

    item["total_tasks"] = total_t
    item["completed_tasks"] = comp_t
    item["progress"] = progress
    item["total_milestones"] = milestone_stats["total_milestones"]
    item["completed_milestones"] = milestone_stats["completed_milestones"]
    item["open_issues"] = issue_open
    item["file_count"] = file_count
    return item


def _compute_reminders(conn, project_row):
    """Build live in-app reminders for deadlines, milestones, tasks, and saved review reminders."""
    pid = project_row["id"]
    sid = project_row["student_id"]
    today = date.today()
    alerts = []

    def _parse_date(val):
        if not val:
            return None
        try:
            return datetime.fromisoformat(val[:10]).date()
        except ValueError:
            return None

    due_d = _parse_date(project_row["due_date"])
    if due_d and project_row["status"] != "Completed":
        diff = (due_d - today).days
        if diff < 0:
            alerts.append({
                "kind": "Project Deadline",
                "severity": "overdue",
                "title": f"Project '{project_row['title']}' is overdue by {abs(diff)} day(s)",
                "due_date": project_row["due_date"],
            })
        elif diff <= 7:
            alerts.append({
                "kind": "Project Deadline",
                "severity": "upcoming",
                "title": f"Project '{project_row['title']}' is due in {diff} day(s)",
                "due_date": project_row["due_date"],
            })

    rev_d = _parse_date(project_row["review_date"])
    if rev_d and project_row["status"] != "Completed":
        diff = (rev_d - today).days
        if 0 <= diff <= 7:
            alerts.append({
                "kind": "Review Date",
                "severity": "upcoming",
                "title": f"Project review scheduled in {diff} day(s)",
                "due_date": project_row["review_date"],
            })

    pending_milestones = conn.execute(
        "SELECT title, due_date, status FROM project_milestones WHERE project_id = ? AND student_id = ? AND status != 'Completed'",
        (pid, sid),
    ).fetchall()
    for m in pending_milestones:
        alerts.append({
            "kind": "Pending Milestone",
            "severity": "info",
            "title": f"Milestone '{m['title']}' is {m['status']}",
            "due_date": m["due_date"] or "",
        })

    incomplete_tasks = conn.execute(
        "SELECT title, due_date, status, priority FROM project_tasks WHERE project_id = ? AND student_id = ? AND status != 'Completed'",
        (pid, sid),
    ).fetchall()
    for t in incomplete_tasks:
        td = _parse_date(t["due_date"])
        if td and (today - td).days > 3:
            alerts.append({
                "kind": "Long-Overdue Task",
                "severity": "overdue",
                "title": f"Task '{t['title']}' is overdue by {(today - td).days} day(s)",
                "due_date": t["due_date"],
            })
        elif td and (td - today).days < 0:
            alerts.append({
                "kind": "Overdue Task",
                "severity": "overdue",
                "title": f"Task '{t['title']}' is past due",
                "due_date": t["due_date"],
            })
        else:
            alerts.append({
                "kind": "Incomplete Task",
                "severity": "upcoming",
                "title": f"Task '{t['title']}' ({t['priority']} • {t['status']})",
                "due_date": t["due_date"] or "",
            })

    saved = conn.execute(
        "SELECT * FROM project_reminders WHERE project_id = ? AND student_id = ? AND is_dismissed = 0 ORDER BY remind_at ASC",
        (pid, sid),
    ).fetchall()

    return {"live_alerts": alerts, "saved_reminders": [dict(r) for r in saved]}


# =========================
# PROJECTS CRUD
# =========================

@projects_bp.route("/projects", methods=["GET"])
def get_projects():
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    q = (request.args.get("q") or "").strip().lower()
    category = (request.args.get("category") or "").strip()
    status = (request.args.get("status") or "").strip()

    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM projects WHERE student_id = ? ORDER BY updated_at DESC, id DESC",
        (student_id,),
    ).fetchall()
    projects = [_serialize_project(conn, r) for r in rows]
    conn.close()

    if q:
        projects = [
            p for p in projects
            if q in p["title"].lower()
            or q in (p["description"] or "").lower()
            or q in (p["technologies"] or "").lower()
            or q in (p["category"] or "").lower()
        ]
    if category and category != "All":
        projects = [p for p in projects if p["category"] == category]
    if status and status != "All":
        projects = [p for p in projects if p["status"] == status]

    return jsonify(projects), 200


@projects_bp.route("/projects", methods=["POST"])
def create_project():
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()

    if not student_id or not title:
        return jsonify({"message": "Student ID and project title required"}), 400

    category = data.get("category", "College Project")
    status = data.get("status", "Not Started")
    if category not in VALID_CATEGORIES:
        return jsonify({"message": "Invalid project category"}), 400
    if status not in VALID_PROJECT_STATUSES:
        return jsonify({"message": "Invalid project status"}), 400

    conn = get_db()
    if not _ensure_student(conn, student_id):
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO projects (
            student_id, title, description, category, technologies,
            start_date, due_date, review_date, github_url, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            student_id,
            title,
            (data.get("description") or "").strip(),
            category,
            (data.get("technologies") or "").strip(),
            (data.get("start_date") or "").strip(),
            (data.get("due_date") or "").strip(),
            (data.get("review_date") or "").strip(),
            (data.get("github_url") or "").strip(),
            status,
        ),
    )
    project_id = cursor.lastrowid

    # Initialize default GitHub notes row linked to project
    conn.execute(
        "INSERT INTO project_github_notes (project_id, student_id, repo_url) VALUES (?, ?, ?)",
        (project_id, student_id, (data.get("github_url") or "").strip()),
    )

    conn.commit()
    row = _get_student_project(conn, project_id, student_id)
    created = _serialize_project(conn, row)
    conn.close()

    return jsonify({"message": "Project created", "project": created}), 201


@projects_bp.route("/projects/<int:project_id>", methods=["GET"])
def get_project_detail(project_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    row = _get_student_project(conn, project_id, student_id)
    if not row:
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    project = _serialize_project(conn, row)

    milestones = [
        dict(m) for m in conn.execute(
            "SELECT * FROM project_milestones WHERE project_id = ? AND student_id = ? ORDER BY sort_order ASC, id ASC",
            (project_id, student_id),
        ).fetchall()
    ]
    tasks = [
        dict(t) for t in conn.execute(
            "SELECT * FROM project_tasks WHERE project_id = ? AND student_id = ? ORDER BY id ASC",
            (project_id, student_id),
        ).fetchall()
    ]
    gh = conn.execute(
        "SELECT * FROM project_github_notes WHERE project_id = ? AND student_id = ?",
        (project_id, student_id),
    ).fetchone()
    journal = [
        dict(j) for j in conn.execute(
            "SELECT * FROM project_journal WHERE project_id = ? AND student_id = ? ORDER BY entry_date DESC, id DESC",
            (project_id, student_id),
        ).fetchall()
    ]
    issues = [
        dict(i) for i in conn.execute(
            "SELECT * FROM project_issues WHERE project_id = ? AND student_id = ? ORDER BY updated_at DESC, id DESC",
            (project_id, student_id),
        ).fetchall()
    ]
    files = [
        dict(f) for f in conn.execute(
            "SELECT * FROM project_files WHERE project_id = ? AND student_id = ? ORDER BY created_at DESC, id DESC",
            (project_id, student_id),
        ).fetchall()
    ]
    reminders = _compute_reminders(conn, row)
    conn.close()

    return jsonify({
        "project": project,
        "milestones": milestones,
        "tasks": tasks,
        "github_notes": dict(gh) if gh else {"repo_url": project["github_url"], "branch_name": "main", "last_commit": "", "pr_url": "", "checklist_json": "{}", "notes": ""},
        "journal": journal,
        "issues": issues,
        "files": files,
        "reminders": reminders,
    }), 200


@projects_bp.route("/projects/<int:project_id>", methods=["PUT"])
def update_project(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = _get_student_project(conn, project_id, student_id)
    if not existing:
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    title = (data.get("title") or existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Project title cannot be empty"}), 400

    category = data.get("category", existing["category"])
    status = data.get("status", existing["status"])
    if category not in VALID_CATEGORIES:
        conn.close()
        return jsonify({"message": "Invalid project category"}), 400
    if status not in VALID_PROJECT_STATUSES:
        conn.close()
        return jsonify({"message": "Invalid project status"}), 400

    conn.execute(
        """
        UPDATE projects
        SET title = ?, description = ?, category = ?, technologies = ?,
            start_date = ?, due_date = ?, review_date = ?, github_url = ?,
            status = ?, reminder_sent = 0, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (
            title,
            data.get("description", existing["description"]).strip(),
            category,
            data.get("technologies", existing["technologies"]).strip(),
            data.get("start_date", existing["start_date"]).strip(),
            data.get("due_date", existing["due_date"]).strip(),
            data.get("review_date", existing["review_date"]).strip(),
            data.get("github_url", existing["github_url"]).strip(),
            status,
            project_id,
            student_id,
        ),
    )
    conn.commit()
    updated = _serialize_project(conn, _get_student_project(conn, project_id, student_id))
    conn.close()

    return jsonify({"message": "Project updated", "project": updated}), 200


@projects_bp.route("/projects/<int:project_id>", methods=["DELETE"])
def delete_project(project_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = _get_student_project(conn, project_id, student_id)
    if not existing:
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    conn.execute("DELETE FROM projects WHERE id = ? AND student_id = ?", (project_id, student_id))
    conn.commit()
    conn.close()

    proj_dir = os.path.join(UPLOAD_ROOT, f"student_{int(student_id)}", f"project_{int(project_id)}")
    if os.path.isdir(proj_dir):
        shutil.rmtree(proj_dir, ignore_errors=True)

    return jsonify({"message": "Project deleted"}), 200


# =========================
# MILESTONES CRUD
# =========================

@projects_bp.route("/projects/<int:project_id>/milestones", methods=["POST"])
def add_milestone(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    status = data.get("status", "Pending")
    due_date = (data.get("due_date") or "").strip()

    if not student_id or not title:
        return jsonify({"message": "Student ID and milestone title required"}), 400
    if status not in VALID_MILESTONE_STATUSES:
        return jsonify({"message": "Invalid milestone status"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO project_milestones (project_id, student_id, title, status, due_date)
        VALUES (?, ?, ?, ?, ?)
        """,
        (project_id, student_id, title, status, due_date),
    )
    _touch_project(conn, project_id, student_id)
    conn.commit()
    mid = cursor.lastrowid
    conn.close()

    return jsonify({"message": "Milestone added", "id": mid}), 201


@projects_bp.route("/project-milestones/<int:milestone_id>", methods=["PUT"])
def update_milestone(milestone_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_milestones WHERE id = ? AND student_id = ?",
        (milestone_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Milestone not found"}), 404

    title = (data.get("title") or existing["title"]).strip()
    status = data.get("status", existing["status"])
    if status not in VALID_MILESTONE_STATUSES:
        conn.close()
        return jsonify({"message": "Invalid milestone status"}), 400

    conn.execute(
        """
        UPDATE project_milestones
        SET title = ?, status = ?, due_date = ?
        WHERE id = ? AND student_id = ?
        """,
        (title, status, data.get("due_date", existing["due_date"]).strip(), milestone_id, student_id),
    )
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()

    return jsonify({"message": "Milestone updated"}), 200


@projects_bp.route("/project-milestones/<int:milestone_id>", methods=["DELETE"])
def delete_milestone(milestone_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT project_id FROM project_milestones WHERE id = ? AND student_id = ?",
        (milestone_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Milestone not found"}), 404

    conn.execute("DELETE FROM project_milestones WHERE id = ? AND student_id = ?", (milestone_id, student_id))
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()

    return jsonify({"message": "Milestone deleted"}), 200


# =========================
# PROJECT TASKS CRUD
# =========================

@projects_bp.route("/projects/<int:project_id>/tasks", methods=["POST"])
def add_project_task(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    priority = data.get("priority", "Medium")
    status = data.get("status", "Pending")

    if not student_id or not title:
        return jsonify({"message": "Student ID and task title required"}), 400
    if priority not in VALID_TASK_PRIORITIES:
        return jsonify({"message": "Invalid task priority"}), 400
    if status not in VALID_TASK_STATUSES:
        return jsonify({"message": "Invalid task status"}), 400

    conn = get_db()
    proj = _get_student_project(conn, project_id, student_id)
    if not proj:
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    milestone_id = data.get("milestone_id") or None
    if milestone_id is not None:
        m = conn.execute(
            "SELECT id FROM project_milestones WHERE id = ? AND project_id = ? AND student_id = ?",
            (milestone_id, project_id, student_id),
        ).fetchone()
        if not m:
            conn.close()
            return jsonify({"message": "Milestone not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO project_tasks (
            project_id, milestone_id, student_id, title, description, priority, status, due_date
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            milestone_id,
            student_id,
            title,
            (data.get("description") or "").strip(),
            priority,
            status,
            (data.get("due_date") or "").strip(),
        ),
    )
    _touch_project(conn, project_id, student_id)
    conn.commit()
    tid = cursor.lastrowid
    updated_proj = _serialize_project(conn, _get_student_project(conn, project_id, student_id))
    conn.close()

    return jsonify({"message": "Task added", "id": tid, "project": updated_proj}), 201


@projects_bp.route("/project-tasks/<int:task_id>", methods=["PUT"])
def update_project_task(task_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_tasks WHERE id = ? AND student_id = ?",
        (task_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Task not found"}), 404

    title = (data.get("title") or existing["title"]).strip()
    priority = data.get("priority", existing["priority"])
    status = data.get("status", existing["status"])

    if priority not in VALID_TASK_PRIORITIES:
        conn.close()
        return jsonify({"message": "Invalid task priority"}), 400
    if status not in VALID_TASK_STATUSES:
        conn.close()
        return jsonify({"message": "Invalid task status"}), 400

    milestone_id = data.get("milestone_id", existing["milestone_id"])
    if milestone_id == "":
        milestone_id = None

    conn.execute(
        """
        UPDATE project_tasks
        SET title = ?, description = ?, priority = ?, status = ?, due_date = ?, milestone_id = ?, reminder_sent = 0
        WHERE id = ? AND student_id = ?
        """,
        (
            title,
            data.get("description", existing["description"]).strip(),
            priority,
            status,
            data.get("due_date", existing["due_date"]).strip(),
            milestone_id,
            task_id,
            student_id,
        ),
    )
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    updated_proj = _serialize_project(conn, _get_student_project(conn, existing["project_id"], student_id))
    conn.close()

    return jsonify({"message": "Task updated", "project": updated_proj}), 200


@projects_bp.route("/project-tasks/<int:task_id>", methods=["DELETE"])
def delete_project_task(task_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT project_id FROM project_tasks WHERE id = ? AND student_id = ?",
        (task_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Task not found"}), 404

    conn.execute("DELETE FROM project_tasks WHERE id = ? AND student_id = ?", (task_id, student_id))
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    updated_proj = _serialize_project(conn, _get_student_project(conn, existing["project_id"], student_id))
    conn.close()

    return jsonify({"message": "Task deleted", "project": updated_proj}), 200


# =========================
# GITHUB NOTES
# =========================

@projects_bp.route("/projects/<int:project_id>/github", methods=["PUT"])
def save_github_notes(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    repo_url = (data.get("repo_url") or "").strip()
    branch_name = (data.get("branch_name") or "main").strip()
    last_commit = (data.get("last_commit") or "").strip()
    pr_url = (data.get("pr_url") or "").strip()
    checklist = data.get("checklist") or {}
    checklist_json = json.dumps(checklist) if isinstance(checklist, dict) else str(checklist)
    notes = (data.get("notes") or "").strip()

    existing = conn.execute(
        "SELECT id FROM project_github_notes WHERE project_id = ? AND student_id = ?",
        (project_id, student_id),
    ).fetchone()

    if existing:
        conn.execute(
            """
            UPDATE project_github_notes
            SET repo_url = ?, branch_name = ?, last_commit = ?, pr_url = ?,
                checklist_json = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
            WHERE project_id = ? AND student_id = ?
            """,
            (repo_url, branch_name, last_commit, pr_url, checklist_json, notes, project_id, student_id),
        )
    else:
        conn.execute(
            """
            INSERT INTO project_github_notes (
                project_id, student_id, repo_url, branch_name, last_commit, pr_url, checklist_json, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (project_id, student_id, repo_url, branch_name, last_commit, pr_url, checklist_json, notes),
        )

    if repo_url:
        conn.execute(
            "UPDATE projects SET github_url = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND student_id = ?",
            (repo_url, project_id, student_id),
        )
    else:
        _touch_project(conn, project_id, student_id)

    conn.commit()
    conn.close()
    return jsonify({"message": "GitHub notes saved"}), 200


# =========================
# DEVELOPMENT JOURNAL
# =========================

@projects_bp.route("/projects/<int:project_id>/journal", methods=["POST"])
def add_journal_entry(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    entry_date = (data.get("entry_date") or date.today().isoformat()).strip()
    worked_on = (data.get("worked_on") or "").strip()

    if not student_id or not worked_on:
        return jsonify({"message": "Student ID and 'What I worked on' required"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO project_journal (
            project_id, student_id, entry_date, worked_on, completed_today, problems, solutions, next_steps
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            student_id,
            entry_date,
            worked_on,
            (data.get("completed_today") or "").strip(),
            (data.get("problems") or "").strip(),
            (data.get("solutions") or "").strip(),
            (data.get("next_steps") or "").strip(),
        ),
    )
    _touch_project(conn, project_id, student_id)
    conn.commit()
    jid = cursor.lastrowid
    conn.close()

    return jsonify({"message": "Journal entry saved", "id": jid}), 201


@projects_bp.route("/project-journal/<int:entry_id>", methods=["PUT"])
def update_journal_entry(entry_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_journal WHERE id = ? AND student_id = ?",
        (entry_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Journal entry not found"}), 404

    conn.execute(
        """
        UPDATE project_journal
        SET entry_date = ?, worked_on = ?, completed_today = ?, problems = ?,
            solutions = ?, next_steps = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (
            data.get("entry_date", existing["entry_date"]).strip(),
            data.get("worked_on", existing["worked_on"]).strip(),
            data.get("completed_today", existing["completed_today"]).strip(),
            data.get("problems", existing["problems"]).strip(),
            data.get("solutions", existing["solutions"]).strip(),
            data.get("next_steps", existing["next_steps"]).strip(),
            entry_id,
            student_id,
        ),
    )
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()
    return jsonify({"message": "Journal entry updated"}), 200


@projects_bp.route("/project-journal/<int:entry_id>", methods=["DELETE"])
def delete_journal_entry(entry_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT project_id FROM project_journal WHERE id = ? AND student_id = ?",
        (entry_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Journal entry not found"}), 404

    conn.execute("DELETE FROM project_journal WHERE id = ? AND student_id = ?", (entry_id, student_id))
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()
    return jsonify({"message": "Journal entry deleted"}), 200


# =========================
# PROJECT ISSUES / BLOCKERS
# =========================

@projects_bp.route("/projects/<int:project_id>/issues", methods=["POST"])
def add_issue(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    status = data.get("status", "Open")

    if not student_id or not title:
        return jsonify({"message": "Student ID and issue title required"}), 400
    if status not in VALID_ISSUE_STATUSES:
        return jsonify({"message": "Invalid issue status"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO project_issues (
            project_id, student_id, title, description, error_details, attempted_solutions, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            student_id,
            title,
            (data.get("description") or "").strip(),
            (data.get("error_details") or "").strip(),
            (data.get("attempted_solutions") or "").strip(),
            status,
        ),
    )
    _touch_project(conn, project_id, student_id)
    conn.commit()
    iid = cursor.lastrowid
    conn.close()

    return jsonify({"message": "Issue recorded", "id": iid}), 201


@projects_bp.route("/project-issues/<int:issue_id>", methods=["PUT"])
def update_issue(issue_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_issues WHERE id = ? AND student_id = ?",
        (issue_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Issue not found"}), 404

    status = data.get("status", existing["status"])
    if status not in VALID_ISSUE_STATUSES:
        conn.close()
        return jsonify({"message": "Invalid issue status"}), 400

    conn.execute(
        """
        UPDATE project_issues
        SET title = ?, description = ?, error_details = ?, attempted_solutions = ?,
            status = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND student_id = ?
        """,
        (
            (data.get("title") or existing["title"]).strip(),
            data.get("description", existing["description"]).strip(),
            data.get("error_details", existing["error_details"]).strip(),
            data.get("attempted_solutions", existing["attempted_solutions"]).strip(),
            status,
            issue_id,
            student_id,
        ),
    )
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()
    return jsonify({"message": "Issue updated"}), 200


@projects_bp.route("/project-issues/<int:issue_id>", methods=["DELETE"])
def delete_issue(issue_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT project_id FROM project_issues WHERE id = ? AND student_id = ?",
        (issue_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Issue not found"}), 404

    conn.execute("DELETE FROM project_issues WHERE id = ? AND student_id = ?", (issue_id, student_id))
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()
    return jsonify({"message": "Issue deleted"}), 200


# =========================
# PROJECT FILES
# =========================

@projects_bp.route("/projects/<int:project_id>/files", methods=["POST"])
def upload_project_files(project_id):
    student_id = request.form.get("student_id", type=int)
    category = (request.form.get("category") or "Documentation").strip()

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    files = request.files.getlist("files") or request.files.getlist("file")
    if not files or all(not f.filename for f in files):
        return jsonify({"message": "Please select at least one file"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    uploaded = []
    errors = []

    for f in files:
        if not f or not f.filename:
            continue
        clean_name = secure_filename(f.filename)
        if not clean_name or "." not in clean_name:
            errors.append(f"{f.filename}: missing extension")
            continue

        ext = clean_name.rsplit(".", 1)[1].lower()
        if ext not in ALLOWED_FILE_EXTENSIONS:
            errors.append(f"{f.filename}: unsupported type .{ext}")
            continue

        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)
        if size <= 0:
            errors.append(f"{f.filename}: empty file")
            continue
        if size > MAX_PROJECT_FILE_BYTES:
            errors.append(f"{f.filename}: exceeds 50 MB limit")
            continue

        stored_name = f"{uuid.uuid4().hex}_{clean_name}"
        disk_path = _safe_project_file_path(student_id, project_id, stored_name)
        f.save(disk_path)

        mime_type = f.mimetype or mimetypes.guess_type(clean_name)[0] or "application/octet-stream"
        cursor = conn.execute(
            """
            INSERT INTO project_files (
                project_id, student_id, original_name, stored_name, file_ext, mime_type, file_size, category
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (project_id, student_id, f.filename.strip(), stored_name, ext, mime_type, size, category),
        )
        uploaded.append({"id": cursor.lastrowid, "name": f.filename.strip()})

    _touch_project(conn, project_id, student_id)
    conn.commit()
    conn.close()

    if not uploaded:
        return jsonify({"message": "; ".join(errors) or "Upload failed"}), 400

    msg = f"{len(uploaded)} file(s) uploaded"
    if errors:
        msg += f" ({len(errors)} skipped)"
    return jsonify({"message": msg, "uploaded": uploaded}), 201


@projects_bp.route("/project-files/<int:file_id>", methods=["PUT"])
def rename_project_file(file_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    new_name = (data.get("original_name") or "").strip()

    if not student_id or not new_name:
        return jsonify({"message": "Student ID and file name required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_files WHERE id = ? AND student_id = ?",
        (file_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "File not found"}), 404

    if "." not in new_name and existing["file_ext"]:
        new_name = f"{new_name}.{existing['file_ext']}"

    conn.execute(
        "UPDATE project_files SET original_name = ? WHERE id = ? AND student_id = ?",
        (new_name, file_id, student_id),
    )
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()
    return jsonify({"message": "File renamed"}), 200


def _serve_project_file(file_id, as_attachment):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    f = conn.execute(
        "SELECT * FROM project_files WHERE id = ? AND student_id = ?",
        (file_id, student_id),
    ).fetchone()
    conn.close()
    if not f:
        return jsonify({"message": "File not found"}), 404

    try:
        disk_path = _safe_project_file_path(student_id, f["project_id"], f["stored_name"])
    except ValueError:
        return jsonify({"message": "Invalid file path"}), 400

    if not os.path.isfile(disk_path):
        return jsonify({"message": "File missing on disk"}), 404

    return send_file(
        disk_path,
        mimetype=f["mime_type"] or None,
        as_attachment=as_attachment,
        download_name=f["original_name"],
    )


@projects_bp.route("/project-files/<int:file_id>/download", methods=["GET"])
def download_project_file(file_id):
    return _serve_project_file(file_id, as_attachment=True)


@projects_bp.route("/project-files/<int:file_id>/preview", methods=["GET"])
def preview_project_file(file_id):
    return _serve_project_file(file_id, as_attachment=False)


@projects_bp.route("/project-files/<int:file_id>", methods=["DELETE"])
def delete_project_file(file_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM project_files WHERE id = ? AND student_id = ?",
        (file_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "File not found"}), 404

    conn.execute("DELETE FROM project_files WHERE id = ? AND student_id = ?", (file_id, student_id))
    _touch_project(conn, existing["project_id"], student_id)
    conn.commit()
    conn.close()

    try:
        path = _safe_project_file_path(student_id, existing["project_id"], existing["stored_name"])
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass

    return jsonify({"message": "File deleted"}), 200


# =========================
# PROJECT REMINDERS
# =========================

@projects_bp.route("/projects/<int:project_id>/reminders", methods=["POST"])
def add_project_reminder(project_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    remind_at = (data.get("remind_at") or "").strip()
    reminder_type = (data.get("reminder_type") or "Review Date").strip()

    if not student_id or not title or not remind_at:
        return jsonify({"message": "Student ID, title, and reminder date/time required"}), 400

    conn = get_db()
    if not _get_student_project(conn, project_id, student_id):
        conn.close()
        return jsonify({"message": "Project not found"}), 404

    cursor = conn.execute(
        """
        INSERT INTO project_reminders (project_id, student_id, title, reminder_type, remind_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (project_id, student_id, title, reminder_type, remind_at),
    )
    conn.commit()
    rid = cursor.lastrowid
    conn.close()

    return jsonify({"message": "Reminder added", "id": rid}), 201


@projects_bp.route("/project-reminders/<int:reminder_id>", methods=["DELETE"])
def delete_project_reminder(reminder_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    cursor = conn.execute(
        "DELETE FROM project_reminders WHERE id = ? AND student_id = ?",
        (reminder_id, student_id),
    )
    conn.commit()
    conn.close()

    if cursor.rowcount == 0:
        return jsonify({"message": "Reminder not found"}), 404
    return jsonify({"message": "Reminder deleted"}), 200
