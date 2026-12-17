from database import get_db

def get_student_deadlines(student_id):
    conn = get_db()

    rows = conn.execute("""
        SELECT * FROM deadlines
        WHERE student_id = ?
        ORDER BY due_at ASC
    """, (student_id,)).fetchall()

    conn.close()

    return [dict(row) for row in rows]


def get_deadline(deadline_id, student_id):
    conn = get_db()

    row = conn.execute("""
        SELECT * FROM deadlines
        WHERE id = ? AND student_id = ?
    """, (deadline_id, student_id)).fetchone()

    conn.close()

    return dict(row) if row else None