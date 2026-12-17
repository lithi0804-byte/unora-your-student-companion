import os
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta

from database import get_db


def send_email(to_email, title, due_at):

    smtp_email = os.getenv("SMTP_EMAIL")
    smtp_password = os.getenv("SMTP_PASSWORD")

    if not smtp_email or not smtp_password:
        print("Email configuration missing")
        return False

    message = EmailMessage()
    message["Subject"] = "UNORA Deadline Reminder"
    message["From"] = smtp_email
    message["To"] = to_email

    message.set_content(f"""
Hello!

This is a reminder from UNORA.

Your deadline is approaching:

Task: {title}
Due date: {due_at}

Please complete your task on time.

Stay organized!
UNORA Student Companion
""")

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(smtp_email, smtp_password)
            server.send_message(message)

        return True

    except Exception as error:
        print("EMAIL ERROR:", error)
        return False


def check_deadline_reminders():

    now = datetime.now()
    conn = get_db()

    deadlines = conn.execute("""
        SELECT deadlines.*, students.email
        FROM deadlines
        JOIN students ON students.id = deadlines.student_id
        WHERE deadlines.status != 'Completed'
        AND deadlines.reminder_sent = 0
    """).fetchall()

    for task in deadlines:

        try:
            due = datetime.fromisoformat(task["due_at"])
        except ValueError:
            continue

        reminder_time = due - timedelta(
            hours=task["reminder_hours"]
        )

        if reminder_time <= now <= due:

            sent = send_email(
                task["email"],
                task["title"],
                task["due_at"]
            )

            if sent:
                conn.execute("""
                    UPDATE deadlines
                    SET reminder_sent = 1
                    WHERE id = ?
                """, (task["id"],))

    conn.commit()
    conn.close()


def check_career_reminders():
    """Send non-duplicate email reminders for career goals, roadmap steps, cert expiries, and interviews."""
    today = datetime.now().date()
    conn = get_db()

    def _parse_date(val):
        if not val:
            return None
        try:
            return datetime.fromisoformat(str(val)[:10]).date()
        except ValueError:
            return None

    # 1. Career goals approaching within 3 days
    goals = conn.execute("""
        SELECT cg.*, students.email
        FROM career_goals cg
        JOIN students ON students.id = cg.student_id
        WHERE cg.status != 'Completed' AND cg.reminder_sent = 0 AND cg.target_date != ''
    """).fetchall()
    for g in goals:
        td = _parse_date(g["target_date"])
        if td and 0 <= (td - today).days <= 3:
            if send_email(g["email"], f"Career Goal Approaching: {g['title']}", g["target_date"]):
                conn.execute("UPDATE career_goals SET reminder_sent = 1 WHERE id = ?", (g["id"],))

    # 2. Roadmap steps approaching within 3 days
    steps = conn.execute("""
        SELECT rs.*, lr.title AS roadmap_title, students.email
        FROM roadmap_steps rs
        JOIN learning_roadmaps lr ON lr.id = rs.roadmap_id
        JOIN students ON students.id = rs.student_id
        WHERE rs.is_completed = 0 AND rs.reminder_sent = 0 AND rs.target_date != ''
    """).fetchall()
    for s in steps:
        td = _parse_date(s["target_date"])
        if td and 0 <= (td - today).days <= 3:
            if send_email(s["email"], f"Roadmap Step [{s['roadmap_title']}]: {s['title']}", s["target_date"]):
                conn.execute("UPDATE roadmap_steps SET reminder_sent = 1 WHERE id = ?", (s["id"],))

    # 3. Certification expiry approaching within 14 days
    certs = conn.execute("""
        SELECT c.*, students.email
        FROM certifications c
        JOIN students ON students.id = c.student_id
        WHERE c.expiry_reminder_sent = 0 AND c.expiry_date != ''
    """).fetchall()
    for c in certs:
        ed = _parse_date(c["expiry_date"])
        if ed and 0 <= (ed - today).days <= 14:
            if send_email(c["email"], f"Certification Expiring: {c['name']}", c["expiry_date"]):
                conn.execute("UPDATE certifications SET expiry_reminder_sent = 1 WHERE id = ?", (c["id"],))

    # 4. Internship interviews approaching within 3 days
    internships = conn.execute("""
        SELECT i.*, students.email
        FROM internships i
        JOIN students ON students.id = i.student_id
        WHERE i.status != 'Rejected' AND i.reminder_sent = 0 AND i.interview_date != ''
    """).fetchall()
    for it in internships:
        ivd = _parse_date(it["interview_date"])
        if ivd and 0 <= (ivd - today).days <= 3:
            if send_email(it["email"], f"Internship Interview: {it['company']} ({it['role']})", it["interview_date"]):
                conn.execute("UPDATE internships SET reminder_sent = 1 WHERE id = ?", (it["id"],))

    conn.commit()
    conn.close()


def check_project_reminders():
    """Send non-duplicate email reminders for due projects, tasks, and custom project reminders."""
    now = datetime.now()
    conn = get_db()

    # 1. Saved project reminders (e.g. review dates / custom reminders)
    saved = conn.execute("""
        SELECT project_reminders.*, students.email, projects.title AS project_title
        FROM project_reminders
        JOIN students ON students.id = project_reminders.student_id
        JOIN projects ON projects.id = project_reminders.project_id
        WHERE project_reminders.email_sent = 0
          AND project_reminders.is_dismissed = 0
    """).fetchall()

    for rem in saved:
        try:
            rem_dt = datetime.fromisoformat(rem["remind_at"])
        except ValueError:
            continue
        if rem_dt <= now:
            sent = send_email(
                rem["email"],
                f"[{rem['project_title']}] {rem['title']}",
                rem["remind_at"]
            )
            if sent:
                conn.execute(
                    "UPDATE project_reminders SET email_sent = 1 WHERE id = ?",
                    (rem["id"],)
                )

    # 2. Project deadlines due within 24 hours
    due_projects = conn.execute("""
        SELECT projects.*, students.email
        FROM projects
        JOIN students ON students.id = projects.student_id
        WHERE projects.status != 'Completed'
          AND projects.reminder_sent = 0
          AND projects.due_date != ''
    """).fetchall()

    for proj in due_projects:
        try:
            due_dt = datetime.fromisoformat(proj["due_date"])
        except ValueError:
            continue
        if due_dt - timedelta(hours=24) <= now <= due_dt + timedelta(hours=24):
            sent = send_email(
                proj["email"],
                f"Project Deadline: {proj['title']}",
                proj["due_date"]
            )
            if sent:
                conn.execute(
                    "UPDATE projects SET reminder_sent = 1 WHERE id = ?",
                    (proj["id"],)
                )

    conn.commit()
    conn.close()


def check_career_reminders():
    """Send non-duplicate email reminders for career goals, roadmap steps, cert expiries, and interviews."""
    today = datetime.now().date()
    conn = get_db()

    def _parse_date(val):
        if not val:
            return None
        try:
            return datetime.fromisoformat(str(val)[:10]).date()
        except ValueError:
            return None

    # 1. Career goals approaching within 3 days
    goals = conn.execute("""
        SELECT cg.*, students.email
        FROM career_goals cg
        JOIN students ON students.id = cg.student_id
        WHERE cg.status != 'Completed' AND cg.reminder_sent = 0 AND cg.target_date != ''
    """).fetchall()
    for g in goals:
        td = _parse_date(g["target_date"])
        if td and 0 <= (td - today).days <= 3:
            if send_email(g["email"], f"Career Goal Approaching: {g['title']}", g["target_date"]):
                conn.execute("UPDATE career_goals SET reminder_sent = 1 WHERE id = ?", (g["id"],))

    # 2. Roadmap steps approaching within 3 days
    steps = conn.execute("""
        SELECT rs.*, lr.title AS roadmap_title, students.email
        FROM roadmap_steps rs
        JOIN learning_roadmaps lr ON lr.id = rs.roadmap_id
        JOIN students ON students.id = rs.student_id
        WHERE rs.is_completed = 0 AND rs.reminder_sent = 0 AND rs.target_date != ''
    """).fetchall()
    for s in steps:
        td = _parse_date(s["target_date"])
        if td and 0 <= (td - today).days <= 3:
            if send_email(s["email"], f"Roadmap Step [{s['roadmap_title']}]: {s['title']}", s["target_date"]):
                conn.execute("UPDATE roadmap_steps SET reminder_sent = 1 WHERE id = ?", (s["id"],))

    # 3. Certification expiry approaching within 14 days
    certs = conn.execute("""
        SELECT c.*, students.email
        FROM certifications c
        JOIN students ON students.id = c.student_id
        WHERE c.expiry_reminder_sent = 0 AND c.expiry_date != ''
    """).fetchall()
    for c in certs:
        ed = _parse_date(c["expiry_date"])
        if ed and 0 <= (ed - today).days <= 14:
            if send_email(c["email"], f"Certification Expiring: {c['name']}", c["expiry_date"]):
                conn.execute("UPDATE certifications SET expiry_reminder_sent = 1 WHERE id = ?", (c["id"],))

    # 4. Internship interviews approaching within 3 days
    internships = conn.execute("""
        SELECT i.*, students.email
        FROM internships i
        JOIN students ON students.id = i.student_id
        WHERE i.status != 'Rejected' AND i.reminder_sent = 0 AND i.interview_date != ''
    """).fetchall()
    for it in internships:
        ivd = _parse_date(it["interview_date"])
        if ivd and 0 <= (ivd - today).days <= 3:
            if send_email(it["email"], f"Internship Interview: {it['company']} ({it['role']})", it["interview_date"]):
                conn.execute("UPDATE internships SET reminder_sent = 1 WHERE id = ?", (it["id"],))

    conn.commit()
    conn.close()