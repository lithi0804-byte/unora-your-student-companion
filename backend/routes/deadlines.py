
from flask import Blueprint, request, jsonify
from database import get_db
from datetime import datetime

deadlines_bp = Blueprint("deadlines", __name__)


# =========================
# GET ALL DEADLINES
# =========================

@deadlines_bp.route("/deadlines", methods=["GET"])
def get_deadlines():

    student_id = request.args.get("student_id", type=int)

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    rows = conn.execute("""
        SELECT * FROM deadlines
        WHERE student_id = ?
        ORDER BY due_at ASC
    """, (student_id,)).fetchall()

    conn.close()

    return jsonify([dict(row) for row in rows]), 200


# =========================
# ADD DEADLINE
# =========================

@deadlines_bp.route("/deadlines", methods=["POST"])
def add_deadline():

    data = request.get_json() or {}

    student_id = data.get("student_id")
    title = data.get("title", "").strip()
    due_at = data.get("due_at", "").strip()

    if not student_id or not title or not due_at:
        return jsonify({"message": "Required fields missing"}), 400

    try:
        datetime.fromisoformat(due_at)
    except (ValueError, TypeError):
        return jsonify({"message": "Invalid deadline date"}), 400

    priority = data.get("priority", "Medium")
    category = data.get("category", "Assignment")
    status = data.get("status", "Not Started")
    reminder_hours = data.get("reminder_hours", 24)

    if priority not in ["Urgent", "High", "Medium", "Low"]:
        return jsonify({"message": "Invalid priority"}), 400

    if status not in ["Not Started", "In Progress", "Completed"]:
        return jsonify({"message": "Invalid status"}), 400

    conn = get_db()

    student = conn.execute(
        "SELECT id FROM students WHERE id = ?",
        (student_id,)
    ).fetchone()

    if not student:
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    conn.execute("""
        INSERT INTO deadlines (
            student_id, title, description, subject,
            category, due_at, priority, status, reminder_hours
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        student_id,
        title,
        data.get("description", ""),
        data.get("subject", ""),
        category,
        due_at,
        priority,
        status,
        reminder_hours
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "message": "Deadline created successfully"
    }), 201


# =========================
# UPDATE DEADLINE
# =========================

@deadlines_bp.route("/deadlines/<int:deadline_id>", methods=["PUT"])
def update_deadline(deadline_id):

    data = request.get_json() or {}
    student_id = data.get("student_id")

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    existing = conn.execute("""
        SELECT * FROM deadlines
        WHERE id = ? AND student_id = ?
    """, (deadline_id, student_id)).fetchone()

    if not existing:
        conn.close()
        return jsonify({"message": "Deadline not found"}), 404

    title = data.get("title", existing["title"]).strip()
    due_at = data.get("due_at", existing["due_at"])
    priority = data.get("priority", existing["priority"])
    status = data.get("status", existing["status"])

    try:
        datetime.fromisoformat(due_at)
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"message": "Invalid deadline date"}), 400

    if priority not in ["Urgent", "High", "Medium", "Low"]:
        conn.close()
        return jsonify({"message": "Invalid priority"}), 400

    if status not in ["Not Started", "In Progress", "Completed"]:
        conn.close()
        return jsonify({"message": "Invalid status"}), 400

    conn.execute("""
        UPDATE deadlines
        SET title = ?,
            description = ?,
            subject = ?,
            category = ?,
            due_at = ?,
            priority = ?,
            status = ?,
            reminder_hours = ?,
            reminder_sent = 0
        WHERE id = ? AND student_id = ?
    """, (
        title,
        data.get("description", existing["description"]),
        data.get("subject", existing["subject"]),
        data.get("category", existing["category"]),
        due_at,
        priority,
        status,
        data.get("reminder_hours", existing["reminder_hours"]),
        deadline_id,
        student_id
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "message": "Deadline updated successfully"
    }), 200


# =========================
# DELETE DEADLINE
# =========================

@deadlines_bp.route("/deadlines/<int:deadline_id>", methods=["DELETE"])
def delete_deadline(deadline_id):

    student_id = request.args.get("student_id", type=int)

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    cursor = conn.execute("""
        DELETE FROM deadlines
        WHERE id = ? AND student_id = ?
    """, (deadline_id, student_id))

    conn.commit()
    conn.close()

    if cursor.rowcount == 0:
        return jsonify({"message": "Deadline not found"}), 404

    return jsonify({
        "message": "Deadline deleted successfully"
    }), 200


# =========================
# GET ALL NOTES
# =========================

@deadlines_bp.route("/notes", methods=["GET"])
def get_notes():

    student_id = request.args.get("student_id", type=int)

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    rows = conn.execute("""
        SELECT * FROM notes
        WHERE student_id = ?
        ORDER BY updated_at DESC
    """, (student_id,)).fetchall()

    conn.close()

    return jsonify([dict(row) for row in rows]), 200


# =========================
# ADD OR UPDATE NOTE
# =========================

@deadlines_bp.route("/notes", methods=["POST"])
def save_note():

    data = request.get_json() or {}

    student_id = data.get("student_id")
    title = data.get("title", "Untitled Note").strip()
    content = data.get("content", "")

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    student = conn.execute(
        "SELECT id FROM students WHERE id = ?",
        (student_id,)
    ).fetchone()

    if not student:
        conn.close()
        return jsonify({"message": "Student not found"}), 404

    if data.get("id"):

        cursor = conn.execute("""
            UPDATE notes
            SET title = ?,
                content = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND student_id = ?
        """, (
            title,
            content,
            data["id"],
            student_id
        ))

        if cursor.rowcount == 0:
            conn.close()
            return jsonify({"message": "Note not found"}), 404

    else:

        conn.execute("""
            INSERT INTO notes (
                student_id, title, content
            )
            VALUES (?, ?, ?)
        """, (
            student_id,
            title,
            content
        ))

    conn.commit()
    conn.close()

    return jsonify({
        "message": "Note saved successfully"
    }), 200


# =========================
# DELETE NOTE
# =========================

@deadlines_bp.route("/notes/<int:note_id>", methods=["DELETE"])
def delete_note(note_id):

    student_id = request.args.get("student_id", type=int)

    if not student_id:
        return jsonify({"message": "Student ID required"}), 400

    conn = get_db()

    cursor = conn.execute("""
        DELETE FROM notes
        WHERE id = ? AND student_id = ?
    """, (note_id, student_id))

    conn.commit()
    conn.close()

    if cursor.rowcount == 0:
        return jsonify({"message": "Note not found"}), 404

    return jsonify({
        "message": "Note deleted successfully"
    }), 200
