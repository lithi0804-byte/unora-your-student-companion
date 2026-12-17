
from flask import Blueprint, request, jsonify
from database import get_db
from werkzeug.security import check_password_hash

login_bp = Blueprint("login", __name__)


@login_bp.route("/login", methods=["POST"])
def login():

    data = request.get_json() or {}

    identity = data.get("identity", "").strip()
    password = data.get("password", "")

    if not identity or not password:
        return jsonify({
            "message": "Email/phone and password required"
        }), 400

    conn = get_db()

    student = conn.execute("""
        SELECT * FROM students
        WHERE email = ? OR phone = ?
    """, (identity.lower(), identity)).fetchone()

    conn.close()

    if student is None:
        return jsonify({
            "message": "Account not found"
        }), 404

    if not check_password_hash(student["password"], password):
        return jsonify({
            "message": "Incorrect password"
        }), 401

    return jsonify({
        "message": "Login successful!",
        "name": student["name"],
        "student_id": student["id"]
    }), 200
