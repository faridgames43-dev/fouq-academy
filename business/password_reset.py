"""نسيت كلمة المرور: بدون بريد إلكتروني (لا يوجد خدمة إرسال مفعّلة) —
العميل يرسل طلبًا من صفحة الدخول، فيظهر للإدارة مع إشعار، والإدارة تُصدر كلمة
مؤقتة تُسلَّم له (واتساب مثلًا) ويُجبر على تغييرها عند أول دخول."""
from db import q, q1, ex
from business.accounts import generate_password, hash_password, AccountError
from business.audit import log as audit_log
from business.notifications import create_notification

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
MAX_PENDING_PER_HOUR = 40


def normalize_identifier(raw):
    return (raw or "").strip().translate(AR_DIGITS).replace(" ", "")


def find_user(conn, identifier):
    """يطابق: بريد/جوال المستخدم، أو كود لاعب، أو جوال ولي أمر."""
    ident = normalize_identifier(identifier)
    if not ident:
        return None
    u = q1(conn, "SELECT * FROM users WHERE LOWER(email)=LOWER(?) OR phone=?", (ident, ident))
    if u:
        return u
    p = q1(conn, "SELECT user_id FROM players WHERE UPPER(player_code)=UPPER(?) AND user_id IS NOT NULL", (ident,))
    if p:
        return q1(conn, "SELECT * FROM users WHERE id=?", (p["user_id"],))
    par = q1(conn, "SELECT user_id FROM parents WHERE phone=? AND user_id IS NOT NULL", (ident,))
    if par:
        return q1(conn, "SELECT * FROM users WHERE id=?", (par["user_id"],))
    return None


def create_request(conn, identifier, contact=None):
    """ينشئ طلبًا (أو يحدّث الموجود). لا يكشف للزائر إن كان الحساب موجودًا."""
    ident = normalize_identifier(identifier)[:80]
    if not ident:
        raise AccountError("اكتب كود اللاعب أو الجوال أو البريد الإلكتروني")
    recent = q1(conn, "SELECT COUNT(*) c FROM password_reset_requests WHERE created_at > datetime('now','-1 hour')")["c"]
    if recent >= MAX_PENDING_PER_HOUR:
        raise AccountError("عدد الطلبات كبير الآن، حاول بعد قليل أو تواصل مع الإدارة مباشرة")
    user = find_user(conn, ident)
    if user:
        existing = q1(conn, "SELECT id FROM password_reset_requests WHERE user_id=? AND status='PENDING'", (user["id"],))
    else:
        existing = q1(conn, "SELECT id FROM password_reset_requests WHERE user_id IS NULL AND LOWER(identifier)=LOWER(?) AND status='PENDING'", (ident,))
    contact = (contact or "").strip()[:60] or None
    if existing:
        if contact:
            ex(conn, "UPDATE password_reset_requests SET contact=? WHERE id=?", (contact, existing["id"]))
        return existing["id"]
    rid = ex(conn, "INSERT INTO password_reset_requests(identifier, user_id, contact) VALUES (?,?,?)",
             (ident, user["id"] if user else None, contact))
    create_notification(conn, "PASSWORD_RESET_REQUEST", "طلب استعادة كلمة مرور",
                        f"{(user['name'] if user else 'حساب غير معروف')} — {ident}", dedupe=False)
    return rid


def pending_count(conn):
    return q1(conn, "SELECT COUNT(*) c FROM password_reset_requests WHERE status='PENDING'")["c"]


def list_requests(conn, status="PENDING", limit=100):
    return q(conn, """SELECT r.*, u.name AS user_name, u.role AS user_role, u.active AS user_active
                      FROM password_reset_requests r LEFT JOIN users u ON u.id = r.user_id
                      WHERE r.status=? ORDER BY r.id DESC LIMIT ?""", (status, limit))


def can_handle(admin_role, target_role):
    """اللاعب/ولي الأمر: كل الإدارة. الموظفون والإداريون: المدير العام ومدير المشروع فقط."""
    if target_role in ("PLAYER", "PARENT"):
        return admin_role in ("SUPER_ADMIN", "PROJECT_MANAGER", "BRANCH_MANAGER", "SUPERVISOR")
    return admin_role in ("SUPER_ADMIN", "PROJECT_MANAGER")


def issue_temp_password(conn, request_id, admin_user):
    r = q1(conn, "SELECT * FROM password_reset_requests WHERE id=?", (request_id,))
    if not r or r["status"] != "PENDING":
        raise AccountError("الطلب غير موجود أو تمت معالجته")
    user = q1(conn, "SELECT * FROM users WHERE id=?", (r["user_id"],)) if r["user_id"] else None
    if not user:
        raise AccountError("لا يوجد حساب مطابق لهذا الطلب — تأكد من الكود/الجوال أو أنشئ الحساب")
    if not can_handle(admin_user["role"], user["role"]):
        raise AccountError("لا تملك صلاحية إعادة تعيين كلمة مرور هذا النوع من الحسابات")
    temp = generate_password()
    ex(conn, "UPDATE users SET password_hash=?, must_reset_password=1, active=1 WHERE id=?", (hash_password(temp), user["id"]))
    ex(conn, "UPDATE password_reset_requests SET status='DONE', handled_by=?, handled_at=datetime('now') WHERE id=?",
       (admin_user["id"], request_id))
    audit_log(conn, admin_user["id"], "RESET_PASSWORD_REQUEST", "users", user["id"],
              reason="طلب استعادة كلمة المرور من صفحة الدخول")
    return user, temp


def ignore_request(conn, request_id, admin_user):
    ex(conn, "UPDATE password_reset_requests SET status='IGNORED', handled_by=?, handled_at=datetime('now') WHERE id=? AND status='PENDING'",
       (admin_user["id"], request_id))
