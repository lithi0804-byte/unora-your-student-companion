
import os
from flask import Flask, send_from_directory
from flask_cors import CORS
from apscheduler.schedulers.background import BackgroundScheduler
from dotenv import load_dotenv
import atexit

from database import create_table
from routes.register import register_bp
from routes.login import login_bp
from routes.deadlines import deadlines_bp
from routes.documents import documents_bp
from routes.projects import projects_bp
from routes.career import career_bp
from reminders import check_deadline_reminders, check_project_reminders, check_career_reminders

load_dotenv()

FRONTEND_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "frontend"
)

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
CORS(app)

# Create database tables
create_table()

# Register API routes
app.register_blueprint(register_bp, url_prefix="/api")
app.register_blueprint(login_bp, url_prefix="/api")
app.register_blueprint(deadlines_bp, url_prefix="/api")
app.register_blueprint(documents_bp, url_prefix="/api")
app.register_blueprint(projects_bp, url_prefix="/api")
app.register_blueprint(career_bp, url_prefix="/api")


@app.route("/")
def home():
    return send_from_directory(FRONTEND_DIR, "welcome.html")


# Reminder scheduler
scheduler = BackgroundScheduler()

scheduler.add_job(
    check_deadline_reminders,
    trigger="interval",
    minutes=15,
    id="deadline_reminders",
    replace_existing=True
)

scheduler.add_job(
    check_project_reminders,
    trigger="interval",
    minutes=15,
    id="project_reminders",
    replace_existing=True
)

scheduler.add_job(
    check_career_reminders,
    trigger="interval",
    minutes=15,
    id="career_reminders",
    replace_existing=True
)

scheduler.start()

atexit.register(lambda: scheduler.shutdown())


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)
