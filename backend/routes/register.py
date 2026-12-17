
from flask import Blueprint, request, jsonify
from database import get_db
from werkzeug.security import generate_password_hash

register_bp = Blueprint("register", __name__)

@register_bp.route("/register", methods=["POST"])
def register():
    data = request.get_json() or {}

    name = data.get("name", "").strip()
    email = data.get("email", "").strip().lower()
    phone = data.get("phone", "").strip()
    password = data.get("password", "")

    if not all([name, email, phone, password]):
        return jsonify({"message": "All fields are required"}), 400

    conn = get_db()

    try:
        conn.execute("""
            INSERT INTO students (name, email, phone, password)
            VALUES (?, ?, ?, ?)
        """, (
            name,
            email,
            phone,
            generate_password_hash(password)
        ))

        conn.commit()

        return jsonify({
            "message": "Registration successful!"
        }), 201

    except Exception as e:
        print("REGISTRATION ERROR:", e)

        if "UNIQUE constraint failed" in str(e):
            return jsonify({
                "message": "Email or phone already registered"
            }), 409

        return jsonify({"message": "Registration failed"}), 500

    finally:
        conn.close()
