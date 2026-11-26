
import streamlit as st
import sqlite3
import hashlib
import secrets
import hmac
from contextlib import contextmanager
from datetime import datetime, date
from pathlib import Path
import pandas as pd

APP_DIR = Path(__file__).parent
DB_PATH = APP_DIR / "school_feedback.db"

st.set_page_config(page_title="EduVoice", page_icon="🏫", layout="wide")

POINT_COSTS = {
    "Simple feedback": 10,
    "Detailed feedback": 20,
    "Formal complaint": 35,
    "Administrative request": 50,
    "Principal attention request": 75,
    "Priority administrative escalation": 100,
}
FREE_TYPES = {"Emergency / safeguarding report"}
MAX_BALANCE = 200
MONTHLY_GRANT = 100


VIP_COST = 100
PROFANITY_TERMS = {
    # A small, explicit starter blocklist. Expand carefully for the school's
    # language and local context; avoid broad substring matching.
    "en": {"fuck", "fucking", "motherfucker", "shit", "bullshit", "bitch", "asshole", "bastard", "cunt", "dickhead"},
    "ur": {"لعنتی", "کمینہ", "حرامی", "بےغیرت", "گالی"},
    "roman": {"gaand", "gandu", "chutiya", "chutia", "bhosdike", "madarchod", "behenchod", "harami", "kamina", "kanjar"},
}

def normalize_for_filter(text):
    """Normalize punctuation and case without changing the stored message."""
    import re
    text = (text or "").casefold()
    text = re.sub(r"[\W_]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())

def find_profanity(text):
    """Return matched blocked terms using whole-token matching."""
    normalized = normalize_for_filter(text)
    tokens = set(normalized.split())
    found = set()
    for language_terms in PROFANITY_TERMS.values():
        for term in language_terms:
            normalized_term = normalize_for_filter(term)
            if normalized_term and normalized_term in tokens:
                found.add(term)
    return sorted(found)

def classify_feedback(subject, message, category):
    """Heuristic classification; student sees the result before submission."""
    text = f"{subject or ''} {message or ''}".casefold()
    words = len((message or "").split())
    admin_terms = (
        "admission", "certificate", "fee", "fees", "record", "document",
        "account", "id card", "timetable", "transport", "refund",
        "داخلہ", "فیس", "سرٹیفکیٹ", "ریکارڈ", "ٹائم ٹیبل"
    )
    complaint_terms = (
        "complaint", "complain", "unfair", "mistreatment", "discrimination",
        "bullying", "harassment", "unsafe", "misconduct", " شکایت",
        "بدسلوکی", "ہراسانی", "غنڈہ گردی"
    )
    if any(term in text for term in complaint_terms) or category in {"Discipline", "Safety / safeguarding"}:
        return "Formal complaint"
    if any(term in text for term in admin_terms) or category == "Administration":
        return "Administrative request"
    if words >= 45 or len((message or "").strip()) >= 280:
        return "Detailed feedback"
    return "Simple feedback"

@contextmanager
def db():
    """Open a short-lived SQLite connection and always commit/rollback and close it."""
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA synchronous = FULL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240_000)
    return salt.hex() + "$" + digest.hex()

def verify_password(password, stored):
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        check = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240_000)
        return hmac.compare_digest(check.hex(), digest_hex)
    except Exception:
        return False

def month_key(d=None):
    d = d or date.today()
    return d.strftime("%Y-%m")

def month_distance(old, new):
    oy, om = map(int, old.split("-"))
    ny, nm = map(int, new.split("-"))
    return max(0, (ny - oy) * 12 + (nm - om))

def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('student','teacher','principal')),
            class_name TEXT DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            points INTEGER NOT NULL DEFAULT 0,
            last_grant_month TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL REFERENCES users(id),
            sender_role TEXT NOT NULL,
            category TEXT NOT NULL,
            feedback_type TEXT NOT NULL,
            subject TEXT NOT NULL,
            message TEXT NOT NULL,
            points_spent INTEGER NOT NULL DEFAULT 0,
            priority TEXT NOT NULL DEFAULT 'Normal',
            status TEXT NOT NULL DEFAULT 'Pending',
            created_at TEXT NOT NULL,
            is_private INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS teacher_ratings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL REFERENCES users(id),
            teacher_id INTEGER NOT NULL REFERENCES users(id),
            term TEXT NOT NULL DEFAULT 'Lifetime',
            stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
            comment TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS point_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        # Safe additive migrations for databases created by earlier versions.
        feedback_columns = {row["name"] for row in conn.execute("PRAGMA table_info(feedback)").fetchall()}
        if "is_vip" not in feedback_columns:
            conn.execute("ALTER TABLE feedback ADD COLUMN is_vip INTEGER NOT NULL DEFAULT 0")
        # Enforce one rating per student per teacher for the lifetime of the account.
        # Keep the legacy term column so existing databases can be upgraded safely.
        conn.execute("""
            DELETE FROM teacher_ratings
            WHERE id NOT IN (
                SELECT MAX(id) FROM teacher_ratings GROUP BY student_id, teacher_id
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_teacher_rating_once
            ON teacher_ratings(student_id, teacher_id)
        """)
        principal = conn.execute("SELECT id FROM users WHERE username='principal'").fetchone()
        if not principal:
            conn.execute(
                "INSERT INTO users(username,full_name,password_hash,role,points,last_grant_month) VALUES(?,?,?,?,?,?)",
                ("principal", "School Principal", hash_password("ChangeMe123!"), "principal", 0, month_key())
            )

def grant_monthly_points(user_id):
    with db() as conn:
        row = conn.execute("SELECT points,last_grant_month,role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or row["role"] != "student":
            return
        current = month_key()
        last = row["last_grant_month"] or current
        months = month_distance(last, current)
        if months > 0:
            new_balance = min(MAX_BALANCE, int(row["points"]) + MONTHLY_GRANT * months)
            gained = new_balance - int(row["points"])
            conn.execute("UPDATE users SET points=?,last_grant_month=? WHERE id=?", (new_balance, current, user_id))
            if gained:
                conn.execute("INSERT INTO point_ledger(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                             (user_id, gained, f"Monthly allocation ({months} month(s), capped at {MAX_BALANCE})", datetime.now().isoformat(timespec="seconds")))

def current_user():
    return st.session_state.get("user")

def login():
    st.title("🏫 EduVoice")
    st.caption("A structured platform for student feedback, teacher communication and school administration.")
    with st.container(border=True):
        st.subheader("Sign in")
        username = st.text_input("Username", key="login_username")
        password = st.text_input("Password", type="password", key="login_password")
        if st.button("Login", type="primary", use_container_width=True):
            with db() as conn:
                row = conn.execute("SELECT * FROM users WHERE username=? AND active=1", (username.strip(),)).fetchone()
            if row and verify_password(password, row["password_hash"]):
                st.session_state.user = dict(row)
                if row["role"] == "student":
                    grant_monthly_points(row["id"])
                st.rerun()
            else:
                st.error("Invalid username/password, or this account is inactive.")
    st.info("Demo principal login: username `principal` · password `ChangeMe123!`. Change this password immediately after the first login.")

def refresh_user():
    user = current_user()
    if not user:
        return
    with db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
    if row:
        st.session_state.user = dict(row)

def logout():
    st.session_state.pop("user", None)
    st.rerun()

def show_change_password():
    with st.expander("Change my password"):
        old = st.text_input("Current password", type="password", key="pw_old")
        new = st.text_input("New password (minimum 10 characters)", type="password", key="pw_new")
        confirm = st.text_input("Confirm new password", type="password", key="pw_confirm")
        if st.button("Update password", key="pw_update"):
            if not verify_password(old, current_user()["password_hash"]):
                st.error("Current password is incorrect.")
            elif len(new) < 10:
                st.error("Use at least 10 characters.")
            elif new != confirm:
                st.error("Passwords do not match.")
            else:
                with db() as conn:
                    conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new), current_user()["id"]))
                refresh_user()
                st.success("Password updated.")

def create_account_form():
    st.subheader("Create an account")
    with st.form("create_user_form", clear_on_submit=True):
        c1, c2 = st.columns(2)
        username = c1.text_input("Username")
        full_name = c2.text_input("Full name")
        role = c1.selectbox("Role", ["student", "teacher"])
        class_name = c2.text_input("Class / section (students only)")
        password = st.text_input("Temporary password (minimum 10 characters)", type="password")
        submitted = st.form_submit_button("Create account", type="primary")
    if submitted:
        if not username.strip() or not full_name.strip():
            st.error("Username and full name are required.")
        elif len(password) < 10:
            st.error("Temporary password must be at least 10 characters.")
        else:
            try:
                with db() as conn:
                    conn.execute("""INSERT INTO users(username,full_name,password_hash,role,class_name,points,last_grant_month)
                                    VALUES(?,?,?,?,?,?,?)""",
                                 (username.strip(), full_name.strip(), hash_password(password), role,
                                  class_name.strip() if role == "student" else "", 100 if role == "student" else 0,
                                  month_key()))
                    new_id = conn.execute("SELECT id FROM users WHERE username=?", (username.strip(),)).fetchone()["id"]
                    if role == "student":
                        conn.execute("INSERT INTO point_ledger(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                                     (new_id, 100, "Initial monthly allocation", datetime.now().isoformat(timespec="seconds")))
                st.success(f"Account created for {full_name}. Share the temporary login securely.")
            except sqlite3.IntegrityError:
                st.error("That username is already in use.")

def student_dashboard(user):
    st.title("Student Dashboard")
    with db() as conn:
        row = conn.execute("SELECT points FROM users WHERE id=?", (user["id"],)).fetchone()
    points = int(row["points"])
    c1, c2, c3 = st.columns(3)
    c1.metric("Available points", points)
    c2.metric("Monthly allocation", MONTHLY_GRANT)
    c3.metric("Maximum saved balance", MAX_BALANCE)
    st.caption("Unused points carry over. Monthly allocation is added automatically, up to the 200-point balance cap.")
    tab1, tab2, tab3, tab4 = st.tabs(["Send feedback", "Rate a teacher", "My submissions", "Point history"])

    with tab1:
        st.subheader("Send feedback to school administration")
        st.caption("The system estimates the message type from its content. Review the suggested type and points before submitting.")
        category = st.selectbox(
            "Category",
            ["Academics", "Facilities", "Discipline", "Safety / safeguarding", "Administration", "Suggestions", "Other"],
            key="student_feedback_category",
        )
        subject = st.text_input("Subject", max_chars=120, key="student_feedback_subject")
        message = st.text_area("Your message", height=150, max_chars=4000, key="student_feedback_message")

        route = st.radio(
            "Submission route",
            ["Standard feedback", "VIP / Principal attention", "Emergency / safeguarding"],
            horizontal=True,
            help="VIP is for important non-emergency matters. Emergency reporting is always free.",
        )

        detected_type = classify_feedback(subject, message, category)
        if route == "Emergency / safeguarding":
            feedback_type = "Emergency / safeguarding report"
            cost = 0
            priority = "Emergency"
            is_vip = 0
            st.warning("Free emergency route. Use for immediate danger, bullying, harassment, or safeguarding concerns. If someone is in immediate danger, contact the appropriate trusted adult or emergency service directly as well.")
        elif route == "VIP / Principal attention":
            feedback_type = "VIP / Principal attention"
            cost = VIP_COST
            priority = "VIP"
            is_vip = 1
            st.info(f"VIP submission: {VIP_COST} points. It will be highlighted in the principal's VIP inbox.")
        else:
            feedback_type = detected_type
            cost = POINT_COSTS[detected_type]
            priority = "Normal"
            is_vip = 0
            st.info(f"Automatically classified as **{detected_type}** · Cost: **{cost} points**.")

        st.caption(f"Current balance: {points} points")
        blocked_terms = find_profanity(f"{subject} {message}")
        if blocked_terms:
            st.error("Please remove insulting or profane language before submitting. Describe the incident factually and respectfully.")
        if route != "Emergency / safeguarding" and cost > points:
            st.error(f"Insufficient points. This submission requires {cost} points; your current balance is {points}.")

        submitted = st.button("Confirm and submit feedback", type="primary", use_container_width=True)
        if submitted:
            if not subject.strip() or len(message.strip()) < 10:
                st.error("Enter a subject and a message of at least 10 characters.")
            elif blocked_terms:
                st.error("Submission blocked because the message contains language that is not permitted.")
            elif cost > points:
                st.error("You do not have enough points for this submission.")
            else:
                now = datetime.now().isoformat(timespec="seconds")
                try:
                    with db() as conn:
                        # Deduct and insert in the same transaction. A failed insert rolls back the deduction.
                        if cost:
                            deduction = conn.execute(
                                "UPDATE users SET points=points-? WHERE id=? AND role='student' AND points>=?",
                                (cost, user["id"], cost),
                            )
                            if deduction.rowcount != 1:
                                raise ValueError("Your points changed in another session. Refresh and try again.")
                        conn.execute(
                            """INSERT INTO feedback(
                                sender_id,sender_role,category,feedback_type,subject,message,
                                points_spent,priority,status,created_at,is_private,is_vip
                            ) VALUES(?,?,?,?,?,?,?,?,?,?,0,?)""",
                            (user["id"], "student", category, feedback_type, subject.strip(),
                             message.strip(), cost, priority, "Pending", now, is_vip),
                        )
                        if cost:
                            conn.execute(
                                "INSERT INTO point_ledger(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                                (user["id"], -cost, f"Submitted: {feedback_type}", now),
                            )
                    st.success(f"Feedback submitted successfully. {cost} points deducted." if cost else "Your free emergency report has been submitted.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
                except sqlite3.Error:
                    st.error("The submission could not be saved. No points have been deducted. Please try again.")
    with tab2:
        st.subheader("Teacher ratings")
        st.caption("Ratings are free. Each student account can rate each teacher once. Students can edit their existing rating, but cannot submit another rating for the same teacher.")
        with db() as conn:
            teachers = conn.execute("SELECT id,full_name FROM users WHERE role='teacher' AND active=1 ORDER BY full_name").fetchall()
        if not teachers:
            st.info("No teacher accounts have been added yet.")
        else:
            teacher_map = {t["full_name"]: t["id"] for t in teachers}
            selected_name = st.selectbox("Select teacher", list(teacher_map))
            tid = teacher_map[selected_name]
            with db() as conn:
                stats = conn.execute("SELECT AVG(stars) avg,COUNT(*) n FROM teacher_ratings WHERE teacher_id=?", (tid,)).fetchone()
                comments = conn.execute("""SELECT tr.stars,tr.comment,tr.created_at
                                           FROM teacher_ratings tr
                                           WHERE tr.teacher_id=? AND tr.comment<>'' ORDER BY tr.created_at DESC LIMIT 30""", (tid,)).fetchall()
                existing = conn.execute("SELECT stars,comment FROM teacher_ratings WHERE student_id=? AND teacher_id=?",
                                         (user["id"], tid)).fetchone()
            avg = stats["avg"]
            st.metric("Overall teacher rating", f"{avg:.2f} / 5" if avg is not None else "Not rated yet", f"{stats['n']} ratings")
            st.write("★★★★★" if avg and avg >= 4.5 else ("★★★★☆" if avg and avg >= 3.5 else ("★★★☆☆" if avg else "No ratings yet")))
            with st.form("teacher_rating_form"):
                stars = st.select_slider("Your star rating", options=[1,2,3,4,5], value=int(existing["stars"]) if existing else 5)
                comment = st.text_area("Your feedback (optional)", value=existing["comment"] if existing else "", max_chars=2000)
                save = st.form_submit_button("Save / update rating", type="primary")
            if save:
                if find_profanity(comment):
                    st.error("Please remove insulting or profane language from the review.")
                    st.stop()
                with db() as conn:
                    conn.execute("""INSERT INTO teacher_ratings(student_id,teacher_id,term,stars,comment,created_at)
                                    VALUES(?,?,?,?,?,?)
                                    ON CONFLICT(student_id,teacher_id) DO UPDATE SET
                                    stars=excluded.stars,comment=excluded.comment,created_at=excluded.created_at""",
                                 (user["id"], tid, "Lifetime", stars, comment.strip(), datetime.now().isoformat(timespec="seconds")))
                st.success("Your rating has been saved.")
                st.rerun()
            st.markdown("**Student feedback on this teacher**")
            if comments:
                for item in comments:
                    with st.container(border=True):
                        st.write(f"{'★' * item['stars']}{'☆' * (5-item['stars'])}")
                        st.write(item["comment"] or "No written comment.")
                        st.caption(f"Anonymous student feedback · {item['created_at'][:10]}")
            else:
                st.caption("No written feedback yet.")

    with tab3:
        with db() as conn:
            rows = conn.execute("""SELECT category,feedback_type,subject,message,points_spent,priority,status,created_at
                                   FROM feedback WHERE sender_id=? ORDER BY id DESC""", (user["id"],)).fetchall()
        if rows:
            st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True, hide_index=True)
        else:
            st.info("You have not submitted feedback yet.")

    with tab4:
        with db() as conn:
            rows = conn.execute("SELECT amount,reason,created_at FROM point_ledger WHERE user_id=? ORDER BY id DESC", (user["id"],)).fetchall()
        if rows:
            st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True, hide_index=True)
        else:
            st.info("No point transactions yet.")

def teacher_dashboard(user):
    st.title("Teacher Dashboard")
    st.caption("Use this private channel for employment, salary, account/ID and school-operation concerns.")
    with st.form("teacher_to_admin", clear_on_submit=True):
        category = st.selectbox("Topic", ["Salary / payroll", "Staff ID / account access", "Timetable / workload", "Facilities", "Administration", "Other"])
        subject = st.text_input("Subject")
        message = st.text_area("Message to administration", height=160, max_chars=4000)
        submit = st.form_submit_button("Send privately to administration", type="primary")
    if submit:
        if not subject.strip() or len(message.strip()) < 10:
            st.error("Enter a subject and a message of at least 10 characters.")
        elif find_profanity(f"{subject} {message}"):
            st.error("Please remove insulting or profane language before submitting.")
        else:
            with db() as conn:
                conn.execute("""INSERT INTO feedback(sender_id,sender_role,category,feedback_type,subject,message,
                                points_spent,priority,status,created_at,is_private)
                                VALUES(?,?,?,?,?,?,?,?,?,?,1)""",
                             (user["id"], "teacher", category, "Teacher-to-administration feedback",
                              subject.strip(), message.strip(), 0, "Normal", "Pending",
                              datetime.now().isoformat(timespec="seconds")))
            st.success("Your private message has been sent to administration.")
    st.subheader("My messages")
    with db() as conn:
        rows = conn.execute("""SELECT category,subject,message,status,created_at FROM feedback
                               WHERE sender_id=? ORDER BY id DESC""", (user["id"],)).fetchall()
    if rows:
        st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True, hide_index=True)
    else:
        st.info("No messages sent yet.")

def principal_dashboard(user):
    st.title("Principal / Administration Dashboard")
    with db() as conn:
        counts = conn.execute("""SELECT COUNT(*) total,
            SUM(CASE WHEN status='Pending' THEN 1 ELSE 0 END) pending,
            SUM(CASE WHEN priority='Emergency' AND status<>'Resolved' THEN 1 ELSE 0 END) emergencies,
            SUM(CASE WHEN priority='VIP' AND status<>'Resolved' THEN 1 ELSE 0 END) vip
            FROM feedback""").fetchone()
        rating_count = conn.execute("SELECT COUNT(*) n FROM teacher_ratings").fetchone()["n"]
        user_count = conn.execute("SELECT COUNT(*) n FROM users WHERE role IN ('student','teacher')").fetchone()["n"]
    a,b,c,d,e = st.columns(5)
    a.metric("Total submissions", counts["total"] or 0)
    b.metric("Pending", counts["pending"] or 0)
    c.metric("Unresolved emergencies", counts["emergencies"] or 0)
    d.metric("Unresolved VIP", counts["vip"] or 0)
    e.metric("Teacher ratings", rating_count)
    st.warning("Emergency reports are displayed prominently, but the application is not a monitored emergency-response service. Schools must define real-world response procedures.")
    tabs = st.tabs(["Emergency inbox", "VIP inbox", "All feedback", "Teacher ratings", "Manage accounts", "Change password"])

    def render_feedback_inbox(mode):
        conditions = []
        params = []
        if mode == "Emergency":
            conditions.append("f.priority='Emergency'")
        elif mode == "VIP":
            conditions.append("f.priority='VIP'")
        where_clause = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        query = """SELECT f.*,u.full_name,u.username,u.class_name
                   FROM feedback f JOIN users u ON u.id=f.sender_id""" + where_clause + """
                   ORDER BY CASE f.priority WHEN 'Emergency' THEN 0 WHEN 'VIP' THEN 1
                            WHEN 'Priority' THEN 2 ELSE 3 END,
                            CASE f.status WHEN 'Pending' THEN 0 WHEN 'Reviewing' THEN 1 ELSE 2 END,
                            f.id DESC"""
        with db() as conn:
            rows = conn.execute(query, params).fetchall()
        if not rows:
            st.info("No submissions in this inbox.")
            return
        for r in rows:
            marker = "🚨 " if r["priority"] == "Emergency" else ("⭐ " if r["priority"] == "VIP" else "")
            label = f"{marker}#{r['id']} · {r['subject']} · {r['priority']} · {r['status']}"
            with st.expander(label):
                st.write(f"**From:** {r['full_name']} ({r['sender_role']}) · {r['class_name'] or '—'}")
                st.write(f"**Category:** {r['category']} · **Type:** {r['feedback_type']} · **Points:** {r['points_spent']}")
                st.write(f"**Date:** {r['created_at']}")
                st.write(r["message"])
                new_status = st.selectbox(
                    "Update status", ["Pending", "Reviewing", "Resolved"],
                    index=["Pending", "Reviewing", "Resolved"].index(r["status"]),
                    key=f"status_{r['id']}",
                )
                if st.button("Save status", key=f"save_{r['id']}"):
                    with db() as conn:
                        conn.execute("UPDATE feedback SET status=? WHERE id=?", (new_status, r["id"]))
                    st.success("Status updated.")
                    st.rerun()

    with tabs[0]:
        st.subheader("Emergency reports")
        st.error("Review this inbox frequently. The application does not send external emergency alerts or guarantee that a person is monitoring it.")
        render_feedback_inbox("Emergency")

    with tabs[1]:
        st.subheader("VIP / Principal attention")
        st.info("VIP reports are highlighted for principal review. VIP is not an emergency service.")
        render_feedback_inbox("VIP")

    with tabs[2]:
        st.subheader("All feedback")
        with db() as conn:
            categories = ["All"] + [r["category"] for r in conn.execute("SELECT DISTINCT category FROM feedback ORDER BY category").fetchall()]
        f1, f2, f3 = st.columns(3)
        category_filter = f1.selectbox("Category", categories)
        status_filter = f2.selectbox("Status", ["All", "Pending", "Reviewing", "Resolved"])
        priority_filter = f3.selectbox("Priority", ["All", "Emergency", "VIP", "Priority", "Normal"])
        query = """SELECT f.*,u.full_name,u.username,u.class_name
                   FROM feedback f JOIN users u ON u.id=f.sender_id WHERE 1=1"""
        params = []
        if category_filter != "All":
            query += " AND f.category=?"; params.append(category_filter)
        if status_filter != "All":
            query += " AND f.status=?"; params.append(status_filter)
        if priority_filter != "All":
            query += " AND f.priority=?"; params.append(priority_filter)
        query += """ ORDER BY CASE f.priority WHEN 'Emergency' THEN 0 WHEN 'VIP' THEN 1
                     WHEN 'Priority' THEN 2 ELSE 3 END,
                     CASE f.status WHEN 'Pending' THEN 0 WHEN 'Reviewing' THEN 1 ELSE 2 END, f.id DESC"""
        with db() as conn:
            rows = conn.execute(query, params).fetchall()
        if rows:
            for r in rows:
                marker = "🚨 " if r["priority"] == "Emergency" else ("⭐ " if r["priority"] == "VIP" else "")
                with st.expander(f"{marker}#{r['id']} · {r['subject']} · {r['priority']} · {r['status']}"):
                    st.write(f"**From:** {r['full_name']} ({r['sender_role']}) · {r['class_name'] or '—'}")
                    st.write(f"**Category:** {r['category']} · **Type:** {r['feedback_type']} · **Points:** {r['points_spent']}")
                    st.write(f"**Date:** {r['created_at']}")
                    st.write(r["message"])
                    new_status = st.selectbox("Update status", ["Pending", "Reviewing", "Resolved"],
                                              index=["Pending", "Reviewing", "Resolved"].index(r["status"]),
                                              key=f"all_status_{r['id']}")
                    if st.button("Save status", key=f"all_save_{r['id']}"):
                        with db() as conn:
                            conn.execute("UPDATE feedback SET status=? WHERE id=?", (new_status, r["id"]))
                        st.success("Status updated.")
                        st.rerun()
        else:
            st.info("No submissions match these filters.")
        with db() as conn:
            export_rows = conn.execute("""SELECT f.id,u.full_name,u.role,u.class_name,f.category,f.feedback_type,
                f.subject,f.message,f.points_spent,f.priority,f.status,f.created_at
                FROM feedback f JOIN users u ON u.id=f.sender_id ORDER BY f.id DESC""").fetchall()
        if export_rows:
            export_df = pd.DataFrame([dict(r) for r in export_rows])
            st.download_button("Download all feedback as CSV", export_df.to_csv(index=False).encode("utf-8-sig"),
                               file_name="eduvoice_feedback_export.csv", mime="text/csv")

    with tabs[3]:
        with db() as conn:
            rows = conn.execute("""SELECT t.full_name,COUNT(r.id) rating_count,ROUND(AVG(r.stars),2) average_stars
                                   FROM users t LEFT JOIN teacher_ratings r ON r.teacher_id=t.id
                                   WHERE t.role='teacher' GROUP BY t.id ORDER BY average_stars DESC""").fetchall()
            comments = conn.execute("""SELECT t.full_name,s.full_name student,r.term,r.stars,r.comment,r.created_at
                                       FROM teacher_ratings r JOIN users t ON t.id=r.teacher_id
                                       JOIN users s ON s.id=r.student_id ORDER BY r.created_at DESC""").fetchall()
        if rows:
            st.dataframe(pd.DataFrame([dict(r) for r in rows]), use_container_width=True, hide_index=True)
        if comments:
            st.subheader("Written ratings")
            st.dataframe(pd.DataFrame([dict(r) for r in comments]), use_container_width=True, hide_index=True)
        else:
            st.info("No teacher ratings yet.")

    with tabs[4]:
        create_account_form()
        st.divider()
        st.subheader("Existing accounts")
        with db() as conn:
            users = conn.execute("SELECT id,username,full_name,role,class_name,active FROM users ORDER BY role,full_name").fetchall()
        if users:
            st.dataframe(pd.DataFrame([dict(r) for r in users]), use_container_width=True, hide_index=True)
        st.caption("Account activation/deactivation and password resets are not included in this first version.")

    with tabs[5]:
        show_change_password()

def main():
    init_db()
    user = current_user()
    if not user:
        login()
        return
    refresh_user()
    user = current_user()
    with st.sidebar:
        st.title("EduVoice")
        st.write(f"**{user['full_name']}**")
        st.caption(user["role"].title())
        st.divider()
        if st.button("Log out", use_container_width=True):
            logout()
    if user["role"] == "student":
        student_dashboard(user)
        show_change_password()
    elif user["role"] == "teacher":
        teacher_dashboard(user)
        show_change_password()
    else:
        principal_dashboard(user)

if __name__ == "__main__":
    main()
