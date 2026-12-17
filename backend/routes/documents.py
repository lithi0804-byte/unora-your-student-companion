import os
import uuid
import mimetypes
from flask import Blueprint, request, jsonify, send_file
from werkzeug.utils import secure_filename
from database import get_db

documents_bp = Blueprint("documents", __name__)

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
UPLOAD_ROOT = os.path.join(PROJECT_ROOT, "uploads", "documents")
ALLOWED_EXTENSIONS = {"pdf", "docx", "pptx", "txt", "jpg", "png"}
MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MB
VALID_SUBTASK_STATUSES = {"Pending", "In Progress", "Completed"}


def _ensure_student(conn, student_id):
    """Return True if the student exists in the database."""
    if not student_id:
        return False
    row = conn.execute(
        "SELECT id FROM students WHERE id = ?", (student_id,)
    ).fetchone()
    return row is not None


def _student_upload_dir(student_id):
    """Return and create the student's isolated upload directory."""
    path = os.path.join(UPLOAD_ROOT, f"student_{int(student_id)}")
    os.makedirs(path, exist_ok=True)
    return path


def _safe_disk_path(student_id, stored_name):
    """Resolve a stored filename inside the student's upload directory."""
    base = os.path.abspath(_student_upload_dir(student_id))
    target = os.path.abspath(os.path.join(base, stored_name))
    if not target.startswith(base + os.sep):
        raise ValueError("Invalid file path")
    return target


def _delete_disk_file(student_id, stored_name):
    """Remove a file from disk if it exists."""
    try:
        path = _safe_disk_path(student_id, stored_name)
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _build_folder_map(conn, student_id):
    """Return a dict mapping folder_id -> folder row dict for a student."""
    rows = conn.execute(
        "SELECT * FROM doc_folders WHERE student_id = ? ORDER BY name COLLATE NOCASE ASC",
        (student_id,),
    ).fetchall()
    return {row["id"]: dict(row) for row in rows}


def _folder_path(folder_id, folder_map):
    """Build a human-readable breadcrumb path like 'Semester 5 / Assignments'."""
    parts = []
    seen = set()
    curr = folder_id
    while curr and curr in folder_map and curr not in seen:
        seen.add(curr)
        parts.append(folder_map[curr]["name"])
        curr = folder_map[curr]["parent_id"]
    return " / ".join(reversed(parts)) if parts else "Root"


def _collect_descendant_folder_ids(root_id, folder_map):
    """Return a set containing root_id and all descendant folder IDs."""
    collected = {root_id}
    added = True
    while added:
        added = False
        for fid, folder in folder_map.items():
            if folder["parent_id"] in collected and fid not in collected:
                collected.add(fid)
                added = True
    return collected


def _serialize_document(doc_row, folder_map):
    """Convert a document DB row into a JSON-serializable dict with folder metadata."""
    doc = dict(doc_row)
    fid = doc.get("folder_id")
    doc["folder_name"] = folder_map[fid]["name"] if fid and fid in folder_map else "Root"
    doc["folder_path"] = _folder_path(fid, folder_map)
    return doc


def _serialize_assignment(conn, assignment_row):
    """Return an assignment dict with its subtasks and computed progress."""
    item = dict(assignment_row)
    subtasks = conn.execute(
        """
        SELECT * FROM assignment_subtasks
        WHERE assignment_id = ? AND student_id = ?
        ORDER BY id ASC
        """,
        (item["id"], item["student_id"]),
    ).fetchall()
    subtask_list = [dict(s) for s in subtasks]
    total = len(subtask_list)
    completed = sum(1 for s in subtask_list if s["status"] == "Completed")
    item["subtasks"] = subtask_list
    item["total_subtasks"] = total
    item["completed_subtasks"] = completed
    item["progress"] = round((completed / total) * 100) if total > 0 else 0
    return item


# =========================
# OVERVIEW / SUMMARY
# =========================

@documents_bp.route("/documents/overview", methods=["GET"])
def get_overview():
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    if not _ensure_student(conn, student_id):
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    doc_stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_documents,
            COALESCE(SUM(file_size), 0) AS storage_bytes,
            COALESCE(SUM(CASE WHEN is_favourite = 1 THEN 1 ELSE 0 END), 0) AS favourite_count
        FROM documents
        WHERE student_id = ?
        """,
        (student_id,),
    ).fetchone()

    folder_count = conn.execute(
        "SELECT COUNT(*) AS total_folders FROM doc_folders WHERE student_id = ?",
        (student_id,),
    ).fetchone()["total_folders"]

    folder_map = _build_folder_map(conn, student_id)
    recent_rows = conn.execute(
        """
        SELECT * FROM documents
        WHERE student_id = ?
        ORDER BY last_accessed_at DESC, id DESC
        LIMIT 5
        """,
        (student_id,),
    ).fetchall()
    recent_files = [_serialize_document(r, folder_map) for r in recent_rows]

    subtask_stats = conn.execute(
        """
        SELECT
            COUNT(*) AS total_subtasks,
            COALESCE(SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END), 0) AS completed_subtasks
        FROM assignment_subtasks
        WHERE student_id = ?
        """,
        (student_id,),
    ).fetchone()

    total_assignments = conn.execute(
        "SELECT COUNT(*) AS cnt FROM assignments WHERE student_id = ?",
        (student_id,),
    ).fetchone()["cnt"]

    conn.close()

    total_sub = subtask_stats["total_subtasks"]
    comp_sub = subtask_stats["completed_subtasks"]
    assignment_progress = round((comp_sub / total_sub) * 100) if total_sub > 0 else 0

    return jsonify({
        "total_documents": doc_stats["total_documents"],
        "total_folders": folder_count,
        "favourite_count": doc_stats["favourite_count"],
        "storage_bytes": doc_stats["storage_bytes"],
        "recent_files": recent_files,
        "total_assignments": total_assignments,
        "total_subtasks": total_sub,
        "completed_subtasks": comp_sub,
        "assignment_progress": assignment_progress,
    }), 200


# =========================
# FOLDERS CRUD
# =========================

@documents_bp.route("/doc-folders", methods=["GET"])
def get_folders():
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    folder_map = _build_folder_map(conn, student_id)

    doc_counts = conn.execute(
        """
        SELECT folder_id, COUNT(*) AS cnt
        FROM documents
        WHERE student_id = ? AND folder_id IS NOT NULL
        GROUP BY folder_id
        """,
        (student_id,),
    ).fetchall()
    count_map = {r["folder_id"]: r["cnt"] for r in doc_counts}

    sub_counts = conn.execute(
        """
        SELECT parent_id, COUNT(*) AS cnt
        FROM doc_folders
        WHERE student_id = ? AND parent_id IS NOT NULL
        GROUP BY parent_id
        """,
        (student_id,),
    ).fetchall()
    sub_map = {r["parent_id"]: r["cnt"] for r in sub_counts}

    conn.close()

    result = []
    for fid, folder in folder_map.items():
        item = dict(folder)
        item["path"] = _folder_path(fid, folder_map)
        item["doc_count"] = count_map.get(fid, 0)
        item["subfolder_count"] = sub_map.get(fid, 0)
        result.append(item)

    return jsonify(result), 200


@documents_bp.route("/doc-folders", methods=["POST"])
def create_folder():
    data = request.get_json() or {}
    student_id = data.get("student_id")
    name = (data.get("name") or "").strip()
    parent_id = data.get("parent_id")

    if not student_id or not name:
        return jsonify({"message": "Student ID and folder name required"}), 400

    conn = get_db()
    if not _ensure_student(conn, student_id):
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    if parent_id is not None:
        parent = conn.execute(
            "SELECT id FROM doc_folders WHERE id = ? AND student_id = ?",
            (parent_id, student_id),
        ).fetchone()
        if not parent:
            conn.close()
            return jsonify({"message": "Parent folder not found"}), 404

    duplicate = conn.execute(
        """
        SELECT id FROM doc_folders
        WHERE student_id = ?
          AND name = ? COLLATE NOCASE
          AND ((parent_id IS NULL AND ? IS NULL) OR parent_id = ?)
        """,
        (student_id, name, parent_id, parent_id),
    ).fetchone()
    if duplicate:
        conn.close()
        return jsonify({"message": "A folder with this name already exists here"}), 409

    cursor = conn.execute(
        "INSERT INTO doc_folders (student_id, parent_id, name) VALUES (?, ?, ?)",
        (student_id, parent_id, name),
    )
    conn.commit()
    folder_id = cursor.lastrowid
    conn.close()

    return jsonify({"message": "Folder created", "id": folder_id}), 201


@documents_bp.route("/doc-folders/<int:folder_id>", methods=["PUT"])
def update_folder(folder_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    name = (data.get("name") or "").strip()

    if not student_id or not name:
        return jsonify({"message": "Student ID and folder name required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM doc_folders WHERE id = ? AND student_id = ?",
        (folder_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Folder not found"}), 404

    duplicate = conn.execute(
        """
        SELECT id FROM doc_folders
        WHERE student_id = ?
          AND id != ?
          AND name = ? COLLATE NOCASE
          AND ((parent_id IS NULL AND ? IS NULL) OR parent_id = ?)
        """,
        (student_id, folder_id, name, existing["parent_id"], existing["parent_id"]),
    ).fetchone()
    if duplicate:
        conn.close()
        return jsonify({"message": "A folder with this name already exists here"}), 409

    conn.execute(
        "UPDATE doc_folders SET name = ? WHERE id = ? AND student_id = ?",
        (name, folder_id, student_id),
    )
    conn.commit()
    conn.close()

    return jsonify({"message": "Folder renamed"}), 200


@documents_bp.route("/doc-folders/<int:folder_id>", methods=["DELETE"])
def delete_folder(folder_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    folder_map = _build_folder_map(conn, student_id)
    if folder_id not in folder_map:
        conn.close()
        return jsonify({"message": "Folder not found"}), 404

    target_ids = list(_collect_descendant_folder_ids(folder_id, folder_map))
    placeholders = ",".join("?" for _ in target_ids)
    files_to_remove = conn.execute(
        f"SELECT stored_name FROM documents WHERE student_id = ? AND folder_id IN ({placeholders})",
        [student_id, *target_ids],
    ).fetchall()

    conn.execute(
        "DELETE FROM doc_folders WHERE id = ? AND student_id = ?",
        (folder_id, student_id),
    )
    conn.commit()
    conn.close()

    for row in files_to_remove:
        _delete_disk_file(student_id, row["stored_name"])

    return jsonify({"message": "Folder deleted"}), 200


# =========================
# DOCUMENTS CRUD & SEARCH
# =========================

@documents_bp.route("/documents", methods=["GET"])
def get_documents():
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    folder_param = request.args.get("folder_id", "").strip()
    query = (request.args.get("q") or "").strip().lower()
    file_type = (request.args.get("file_type") or "").strip().lower()
    favourite_only = request.args.get("favourite", "").strip() == "1"
    recent_only = request.args.get("recent", "").strip() == "1"

    conn = get_db()
    folder_map = _build_folder_map(conn, student_id)

    sql = "SELECT * FROM documents WHERE student_id = ?"
    params = [student_id]

    # When searching or filtering globally, search across all folders unless a specific folder is requested
    if folder_param and folder_param != "all" and not query:
        if folder_param == "root":
            sql += " AND folder_id IS NULL"
        else:
            try:
                fid = int(folder_param)
                sql += " AND folder_id = ?"
                params.append(fid)
            except ValueError:
                conn.close()
                return jsonify({"message": "Invalid folder ID"}), 400

    if file_type and file_type != "all":
        sql += " AND LOWER(file_ext) = ?"
        params.append(file_type)

    if favourite_only:
        sql += " AND is_favourite = 1"

    if recent_only:
        sql += " ORDER BY last_accessed_at DESC, id DESC LIMIT 12"
    else:
        sql += " ORDER BY is_favourite DESC, created_at DESC, id DESC"

    rows = conn.execute(sql, params).fetchall()
    conn.close()

    results = [_serialize_document(r, folder_map) for r in rows]

    if query:
        results = [
            doc
            for doc in results
            if (
                query in doc["original_name"].lower()
                or query in doc["folder_name"].lower()
                or query in doc["folder_path"].lower()
                or query in (doc["subject"] or "").lower()
                or query in (doc["tags"] or "").lower()
                or query in (doc["file_ext"] or "").lower()
            )
        ]

    return jsonify(results), 200


@documents_bp.route("/documents/upload", methods=["POST"])
def upload_document():
    student_id = request.form.get("student_id", type=int)
    folder_id_raw = (request.form.get("folder_id") or "").strip()
    subject = (request.form.get("subject") or "").strip()
    tags = (request.form.get("tags") or "").strip()

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    files = request.files.getlist("files") or request.files.getlist("file")
    if not files or all(not f.filename for f in files):
        return jsonify({"message": "Please select at least one file to upload"}), 400

    folder_id = None
    if folder_id_raw and folder_id_raw not in ("root", "null"):
        try:
            folder_id = int(folder_id_raw)
        except ValueError:
            return jsonify({"message": "Invalid folder ID"}), 400

    conn = get_db()
    if not _ensure_student(conn, student_id):
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    if folder_id is not None:
        folder = conn.execute(
            "SELECT id FROM doc_folders WHERE id = ? AND student_id = ?",
            (folder_id, student_id),
        ).fetchone()
        if not folder:
            conn.close()
            return jsonify({"message": "Target folder not found"}), 404

    uploaded = []
    errors = []

    for f in files:
        if not f or not f.filename:
            continue

        clean_name = secure_filename(f.filename)
        if not clean_name or "." not in clean_name:
            errors.append(f"{f.filename}: missing file extension")
            continue

        ext = clean_name.rsplit(".", 1)[1].lower()
        if ext not in ALLOWED_EXTENSIONS:
            errors.append(f"{f.filename}: unsupported type .{ext}")
            continue

        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)

        if size <= 0:
            errors.append(f"{f.filename}: file is empty")
            continue
        if size > MAX_FILE_SIZE_BYTES:
            errors.append(f"{f.filename}: exceeds 20 MB limit")
            continue

        stored_name = f"{uuid.uuid4().hex}_{clean_name}"
        disk_path = _safe_disk_path(student_id, stored_name)
        f.save(disk_path)

        mime_type = f.mimetype or mimetypes.guess_type(clean_name)[0] or "application/octet-stream"

        cursor = conn.execute(
            """
            INSERT INTO documents (
                student_id, folder_id, original_name, stored_name,
                file_ext, mime_type, file_size, subject, tags
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                student_id,
                folder_id,
                f.filename.strip(),
                stored_name,
                ext,
                mime_type,
                size,
                subject,
                tags,
            ),
        )
        uploaded.append({"id": cursor.lastrowid, "name": f.filename.strip()})

    conn.commit()
    conn.close()

    if not uploaded:
        return jsonify({"message": "; ".join(errors) or "Upload failed"}), 400

    msg = f"{len(uploaded)} file(s) uploaded"
    if errors:
        msg += f" ({len(errors)} skipped: {'; '.join(errors)})"

    return jsonify({"message": msg, "uploaded": uploaded}), 201


@documents_bp.route("/documents/<int:doc_id>", methods=["PUT"])
def update_document(doc_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM documents WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Document not found"}), 404

    original_name = (data.get("original_name") or existing["original_name"]).strip()
    if not original_name:
        conn.close()
        return jsonify({"message": "File name cannot be empty"}), 400

    # Keep original extension if user omitted it during rename
    if "." not in original_name and existing["file_ext"]:
        original_name = f"{original_name}.{existing['file_ext']}"

    if "folder_id" in data:
        folder_id = data.get("folder_id")
        if folder_id in ("", "root", None):
            folder_id = None
        else:
            folder_id = int(folder_id)
            folder = conn.execute(
                "SELECT id FROM doc_folders WHERE id = ? AND student_id = ?",
                (folder_id, student_id),
            ).fetchone()
            if not folder:
                conn.close()
                return jsonify({"message": "Target folder not found"}), 404
    else:
        folder_id = existing["folder_id"]

    subject = data.get("subject", existing["subject"])
    tags = data.get("tags", existing["tags"])
    is_favourite = int(bool(data.get("is_favourite", existing["is_favourite"])))

    conn.execute(
        """
        UPDATE documents
        SET original_name = ?, folder_id = ?, subject = ?, tags = ?, is_favourite = ?
        WHERE id = ? AND student_id = ?
        """,
        (original_name, folder_id, subject, tags, is_favourite, doc_id, student_id),
    )
    conn.commit()
    conn.close()

    return jsonify({"message": "Document updated"}), 200


@documents_bp.route("/documents/<int:doc_id>/favourite", methods=["PATCH"])
def toggle_favourite(doc_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT is_favourite FROM documents WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Document not found"}), 404

    new_val = 0 if existing["is_favourite"] else 1
    conn.execute(
        "UPDATE documents SET is_favourite = ? WHERE id = ? AND student_id = ?",
        (new_val, doc_id, student_id),
    )
    conn.commit()
    conn.close()

    return jsonify({"message": "Favourite updated", "is_favourite": new_val}), 200


def _serve_document(doc_id, as_attachment):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    doc = conn.execute(
        "SELECT * FROM documents WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    ).fetchone()
    if not doc:
        conn.close()
        return jsonify({"message": "Document not found"}), 404

    conn.execute(
        "UPDATE documents SET last_accessed_at = CURRENT_TIMESTAMP WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    )
    conn.commit()
    conn.close()

    try:
        disk_path = _safe_disk_path(student_id, doc["stored_name"])
    except ValueError:
        return jsonify({"message": "Invalid file path"}), 400

    if not os.path.isfile(disk_path):
        return jsonify({"message": "File missing from storage"}), 404

    return send_file(
        disk_path,
        mimetype=doc["mime_type"] or None,
        as_attachment=as_attachment,
        download_name=doc["original_name"],
    )


@documents_bp.route("/documents/<int:doc_id>/download", methods=["GET"])
def download_document(doc_id):
    return _serve_document(doc_id, as_attachment=True)


@documents_bp.route("/documents/<int:doc_id>/preview", methods=["GET"])
def preview_document(doc_id):
    return _serve_document(doc_id, as_attachment=False)


@documents_bp.route("/documents/<int:doc_id>", methods=["DELETE"])
def delete_document(doc_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    doc = conn.execute(
        "SELECT stored_name FROM documents WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    ).fetchone()
    if not doc:
        conn.close()
        return jsonify({"message": "Document not found"}), 404

    conn.execute(
        "DELETE FROM documents WHERE id = ? AND student_id = ?",
        (doc_id, student_id),
    )
    conn.commit()
    conn.close()

    _delete_disk_file(student_id, doc["stored_name"])
    return jsonify({"message": "Document deleted"}), 200


# =========================
# ASSIGNMENTS & SUBTASKS
# =========================

@documents_bp.route("/assignments", methods=["GET"])
def get_assignments():
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM assignments WHERE student_id = ? ORDER BY due_at ASC, id DESC",
        (student_id,),
    ).fetchall()
    result = [_serialize_assignment(conn, r) for r in rows]
    conn.close()

    return jsonify(result), 200


@documents_bp.route("/assignments", methods=["POST"])
def create_assignment():
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    subject = (data.get("subject") or "").strip()
    due_at = (data.get("due_at") or "").strip()
    subtasks = data.get("subtasks") or []

    if not student_id or not title:
        return jsonify({"message": "Student ID and assignment title required"}), 400

    conn = get_db()
    if not _ensure_student(conn, student_id):
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    cursor = conn.execute(
        "INSERT INTO assignments (student_id, title, subject, due_at) VALUES (?, ?, ?, ?)",
        (student_id, title, subject, due_at),
    )
    assignment_id = cursor.lastrowid

    for sub in subtasks:
        sub_title = (sub.get("title") if isinstance(sub, dict) else str(sub)).strip()
        if not sub_title:
            continue
        sub_status = sub.get("status", "Pending") if isinstance(sub, dict) else "Pending"
        if sub_status not in VALID_SUBTASK_STATUSES:
            sub_status = "Pending"
        conn.execute(
            """
            INSERT INTO assignment_subtasks (assignment_id, student_id, title, status)
            VALUES (?, ?, ?, ?)
            """,
            (assignment_id, student_id, sub_title, sub_status),
        )

    conn.commit()
    row = conn.execute(
        "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
    ).fetchone()
    created = _serialize_assignment(conn, row)
    conn.close()

    return jsonify({"message": "Assignment created", "assignment": created}), 201


@documents_bp.route("/assignments/<int:assignment_id>", methods=["PUT"])
def update_assignment(assignment_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM assignments WHERE id = ? AND student_id = ?",
        (assignment_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Assignment not found"}), 404

    title = (data.get("title") or existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Title cannot be empty"}), 400

    subject = data.get("subject", existing["subject"]).strip()
    due_at = data.get("due_at", existing["due_at"]).strip()

    conn.execute(
        """
        UPDATE assignments
        SET title = ?, subject = ?, due_at = ?
        WHERE id = ? AND student_id = ?
        """,
        (title, subject, due_at, assignment_id, student_id),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM assignments WHERE id = ?", (assignment_id,)
    ).fetchone()
    updated = _serialize_assignment(conn, row)
    conn.close()

    return jsonify({"message": "Assignment updated", "assignment": updated}), 200


@documents_bp.route("/assignments/<int:assignment_id>", methods=["DELETE"])
def delete_assignment(assignment_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    cursor = conn.execute(
        "DELETE FROM assignments WHERE id = ? AND student_id = ?",
        (assignment_id, student_id),
    )
    conn.commit()
    conn.close()

    if cursor.rowcount == 0:
        return jsonify({"message": "Assignment not found"}), 404

    return jsonify({"message": "Assignment deleted"}), 200


@documents_bp.route("/assignments/<int:assignment_id>/subtasks", methods=["POST"])
def add_subtask(assignment_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    title = (data.get("title") or "").strip()
    status = data.get("status", "Pending")

    if not student_id or not title:
        return jsonify({"message": "Student ID and subtask title required"}), 400

    if status not in VALID_SUBTASK_STATUSES:
        return jsonify({"message": "Invalid subtask status"}), 400

    conn = get_db()
    assignment = conn.execute(
        "SELECT * FROM assignments WHERE id = ? AND student_id = ?",
        (assignment_id, student_id),
    ).fetchone()
    if not assignment:
        conn.close()
        return jsonify({"message": "Assignment not found"}), 404

    conn.execute(
        """
        INSERT INTO assignment_subtasks (assignment_id, student_id, title, status)
        VALUES (?, ?, ?, ?)
        """,
        (assignment_id, student_id, title, status),
    )
    conn.commit()
    updated = _serialize_assignment(conn, assignment)
    conn.close()

    return jsonify({"message": "Subtask added", "assignment": updated}), 201


@documents_bp.route("/subtasks/<int:subtask_id>", methods=["PUT"])
def update_subtask(subtask_id):
    data = request.get_json() or {}
    student_id = data.get("student_id")
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT * FROM assignment_subtasks WHERE id = ? AND student_id = ?",
        (subtask_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Subtask not found"}), 404

    title = (data.get("title") or existing["title"]).strip()
    if not title:
        conn.close()
        return jsonify({"message": "Subtask title cannot be empty"}), 400

    status = data.get("status", existing["status"])
    if status not in VALID_SUBTASK_STATUSES:
        conn.close()
        return jsonify({"message": "Invalid subtask status"}), 400

    conn.execute(
        """
        UPDATE assignment_subtasks
        SET title = ?, status = ?
        WHERE id = ? AND student_id = ?
        """,
        (title, status, subtask_id, student_id),
    )
    conn.commit()

    assignment = conn.execute(
        "SELECT * FROM assignments WHERE id = ?", (existing["assignment_id"],)
    ).fetchone()
    updated = _serialize_assignment(conn, assignment)
    conn.close()

    return jsonify({"message": "Subtask updated", "assignment": updated}), 200


@documents_bp.route("/subtasks/<int:subtask_id>", methods=["DELETE"])
def delete_subtask(subtask_id):
    student_id = request.args.get("student_id", type=int)
    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()
    existing = conn.execute(
        "SELECT assignment_id FROM assignment_subtasks WHERE id = ? AND student_id = ?",
        (subtask_id, student_id),
    ).fetchone()
    if not existing:
        conn.close()
        return jsonify({"message": "Subtask not found"}), 404

    conn.execute(
        "DELETE FROM assignment_subtasks WHERE id = ? AND student_id = ?",
        (subtask_id, student_id),
    )
    conn.commit()
    conn.close()

    return jsonify({"message": "Subtask deleted"}), 200
