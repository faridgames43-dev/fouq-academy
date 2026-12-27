from flask import Blueprint, render_template, request, redirect, url_for, session, flash, g
from werkzeug.security import check_password_hash
from db import get_conn, q1
from business.accounts import change_own_password, AccountError

bp = Blueprint("auth", __name__)

ROLE_HOME = {
    "SUPER_ADMIN": "/dashboard", "PROJECT_MANAGER": "/dashboard", "BRANCH_MANAGER": "/dashboard",
    "SUPERVISOR": "/dashboard", "COACH": "/coach", "PARENT": "/parent", "PLAYER": "/me",
}

@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip().translate(
            str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")).replace(" ", "")
        password = request.form.get("password", "")
        conn = get_conn()
        user = q1(conn, "SELECT * FROM users WHERE email=? OR phone=?", (identifier, identifier))
        if not user:
            # players log in with their FOUQ player code instead of an email/phone
            player = q1(conn, "SELECT user_id FROM players WHERE UPPER(player_code)=UPPER(?) AND user_id IS NOT NULL",
                        (identifier,))
            if player:
                user = q1(conn, "SELECT * FROM users WHERE id=?", (player["user_id"],))
        conn.close()
        if user and check_password_hash(user["password_hash"], password) and user["active"]:
            from business.accounts import needs_rehash, hash_password
            if needs_rehash(user["password_hash"]):
                try:
                    c2 = get_conn()
                    c2.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), user["id"]))
                    c2.commit(); c2.close()
                except Exception:
                    pass
            session["user_id"] = user["id"]
            session["role"] = user["role"]
            return redirect(ROLE_HOME.get(user["role"], "/dashboard"))
        flash_error = "بيانات الدخول غير صحيحة"
        return render_template("login.html", error=flash_error)
    return render_template("login.html")


@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    """طلب استعادة كلمة المرور: لا يكشف إن كان الحساب موجودًا ولا يرسل شيئًا تلقائيًا؛
    الإدارة تستلم الطلب وتُصدر كلمة مؤقتة."""
    from business import password_reset as pr
    if request.method == "POST":
        conn = get_conn()
        try:
            pr.create_request(conn, request.form.get("identifier", ""), request.form.get("contact", ""))
            conn.commit()
            conn.close()
            return render_template("forgot_password.html", sent=True)
        except AccountError as e:
            conn.rollback(); conn.close()
            return render_template("forgot_password.html", error=str(e))
    return render_template("forgot_password.html")


@bp.route("/recover-admin", methods=["GET", "POST"])
def recover_admin():
    """استعادة طارئة لحساب المدير العام: تعمل فقط إذا ضُبط متغير البيئة ADMIN_RECOVERY_KEY
    في Render (يضعه مالك الموقع). بدونه الصفحة غير موجودة."""
    import os, time, hmac
    from werkzeug.exceptions import NotFound
    key = os.environ.get("ADMIN_RECOVERY_KEY", "")
    if len(key) < 8:
        raise NotFound()
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    bucket = _RECOVERY_ATTEMPTS.setdefault(ip, [])
    now = time.time()
    bucket[:] = [t for t in bucket if now - t < 900]
    if request.method == "POST":
        if len(bucket) >= 5:
            return render_template("recover_admin.html", error="محاولات كثيرة، انتظر 15 دقيقة"), 429
        bucket.append(now)
        email = request.form.get("email", "").strip().lower()
        newpw = request.form.get("new_password", "")
        if not hmac.compare_digest(request.form.get("key", "").encode(), key.encode()):
            return render_template("recover_admin.html", error="مفتاح الاستعادة غير صحيح")
        if len(newpw) < 8:
            return render_template("recover_admin.html", error="كلمة المرور 8 أحرف على الأقل")
        from business.accounts import hash_password
        from business.audit import log as audit_log
        conn = get_conn()
        u = q1(conn, "SELECT * FROM users WHERE LOWER(email)=? AND role='SUPER_ADMIN'", (email,))
        if not u:
            conn.close()
            return render_template("recover_admin.html", error="لا يوجد مدير عام بهذا البريد")
        conn.execute("UPDATE users SET password_hash=?, active=1, must_reset_password=0 WHERE id=?",
                     (hash_password(newpw), u["id"]))
        audit_log(conn, u["id"], "ADMIN_RECOVERY", "users", u["id"], reason="استعادة طارئة عبر مفتاح الاستعادة")
        conn.commit(); conn.close()
        return render_template("recover_admin.html", done=True)
    return render_template("recover_admin.html")


_RECOVERY_ATTEMPTS = {}


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/change-password", methods=["GET", "POST"])
def change_password():
    if not session.get("user_id"):
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        conn = get_conn()
        try:
            if request.form.get("new_password", "") != request.form.get("confirm_password", ""):
                raise AccountError("كلمتا المرور الجديدتان غير متطابقتين")
            change_own_password(
                conn, session["user_id"],
                request.form.get("current_password", ""),
                request.form.get("new_password", ""),
            )
            conn.commit()
            conn.close()
            flash("تم تغيير كلمة المرور بنجاح")
            return redirect(ROLE_HOME.get(session.get("role"), "/dashboard"))
        except AccountError as e:
            conn.close()
            flash(str(e))
    forced = bool(g.get("user") and g.user.get("must_reset_password"))
    return render_template("change_password.html", forced=forced)


@bp.route("/")
def root():
    if session.get("user_id"):
        return redirect(ROLE_HOME.get(session.get("role"), "/dashboard"))
    return redirect(url_for("auth.login"))
