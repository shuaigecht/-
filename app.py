from __future__ import annotations

import csv
import hashlib
import hmac
import os
from io import BytesIO, StringIO
import sqlite3
from contextlib import closing
from datetime import datetime
from functools import wraps
from pathlib import Path
from uuid import uuid4

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from openpyxl import Workbook, load_workbook
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("INVENTORY_DB_PATH", str(BASE_DIR / "inventory.db")))

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev-only-change-me")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.getenv("SESSION_COOKIE_SECURE", "0") == "1"


def get_registration_invite_code() -> str:
    """服务器配置的注册授权码；为空表示未开放自助注册。"""
    return os.getenv("REGISTRATION_INVITE_CODE", "").strip()


def registration_allowed() -> bool:
    return bool(get_registration_invite_code())


def verify_invite_code(submitted: str, expected: str) -> bool:
    if not expected:
        return False
    a = hashlib.sha256(submitted.strip().encode("utf-8")).digest()
    b = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(get_db()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                sku TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL,
                color TEXT NOT NULL DEFAULT '',
                size TEXT NOT NULL DEFAULT '',
                warehouse_name TEXT NOT NULL DEFAULT '',
                quantity INTEGER NOT NULL DEFAULT 0 CHECK(quantity >= 0),
                price REAL NOT NULL DEFAULT 0 CHECK(price >= 0),
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS warehouses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS movements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                change_amount INTEGER NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS product_update_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_id INTEGER NOT NULL,
                operator_username TEXT NOT NULL,
                before_data TEXT NOT NULL,
                after_data TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(product_id) REFERENCES products(id) ON DELETE CASCADE
            );
            """
        )
        movement_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(movements)").fetchall()
        }
        if "sale_unit_price" not in movement_columns:
            conn.execute("ALTER TABLE movements ADD COLUMN sale_unit_price REAL")
        if "sale_total_amount" not in movement_columns:
            conn.execute("ALTER TABLE movements ADD COLUMN sale_total_amount REAL")
        product_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(products)").fetchall()
        }
        if "warehouse_name" not in product_columns:
            conn.execute(
                "ALTER TABLE products ADD COLUMN warehouse_name TEXT NOT NULL DEFAULT ''"
            )
        if "color" not in product_columns:
            conn.execute("ALTER TABLE products ADD COLUMN color TEXT NOT NULL DEFAULT ''")
        if "size" not in product_columns:
            conn.execute("ALTER TABLE products ADD COLUMN size TEXT NOT NULL DEFAULT ''")
        conn.execute("UPDATE products SET size = ''")

        default_admin_username = os.getenv("DEFAULT_ADMIN_USERNAME", "admin").strip()
        default_admin_password = os.getenv("DEFAULT_ADMIN_PASSWORD", "123456").strip()
        auto_create_admin = os.getenv("AUTO_CREATE_ADMIN", "1") == "1"

        user_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "is_admin" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0"
            )

        admin_exists = conn.execute(
            "SELECT id FROM users WHERE username = ?", (default_admin_username,)
        ).fetchone()
        if auto_create_admin and default_admin_username and default_admin_password and not admin_exists:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, created_at, is_admin)
                VALUES (?, ?, ?, 1)
                """,
                (
                    default_admin_username,
                    generate_password_hash(default_admin_password),
                    now_iso(),
                ),
            )
        conn.execute(
            "UPDATE users SET is_admin = 1 WHERE username = ? AND TRIM(username) != ''",
            (default_admin_username,),
        )
        conn.commit()


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def normalize_date_range(start_date: str, end_date: str) -> tuple[str, str]:
    start = start_date.strip()
    end = end_date.strip()
    if start:
        datetime.strptime(start, "%Y-%m-%d")
    if end:
        datetime.strptime(end, "%Y-%m-%d")
    if start and end and start > end:
        raise ValueError("invalid date range")
    return start, end


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("请先登录。", "warning")
            return redirect(url_for("login"))
        return view_func(*args, **kwargs)

    return wrapped


def admin_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not session.get("is_admin"):
            flash("需要管理员权限。", "danger")
            return redirect(url_for("index"))
        return view_func(*args, **kwargs)

    return wrapped


def get_warehouse_options(conn: sqlite3.Connection) -> list[str]:
    return [
        row["warehouse_name"]
        for row in conn.execute(
            """
            SELECT DISTINCT warehouse_name
            FROM products
            WHERE warehouse_name IS NOT NULL AND TRIM(warehouse_name) != ''
            ORDER BY warehouse_name
            """
        ).fetchall()
    ]


def resolve_warehouse_name(
    selected_name: str, custom_name: str
) -> tuple[str | None, str | None]:
    custom = custom_name.strip()
    selected = selected_name.strip()
    warehouse_name = custom if custom else selected
    if not warehouse_name:
        return None, "请选择仓库或输入新仓库名称。"
    if len(warehouse_name) > 50:
        return None, "仓库名称不能超过 50 个字符。"
    return warehouse_name, None


def cleanup_empty_warehouses(conn: sqlite3.Connection) -> None:
    # Keep warehouses table aligned with product reality:
    # remove warehouse names that currently have no products.
    conn.execute(
        """
        DELETE FROM warehouses
        WHERE name NOT IN (
            SELECT DISTINCT warehouse_name
            FROM products
            WHERE warehouse_name IS NOT NULL AND TRIM(warehouse_name) != ''
        )
        """
    )


def generate_internal_sku() -> str:
    return f"AUTO-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8].upper()}"


IMPORT_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("名称", "商品名称", "name"),
    "category": ("分类", "category"),
    "color": ("颜色", "color"),
    "warehouse": ("仓库", "warehouse", "warehouse_name"),
    "quantity": ("库存", "数量", "quantity"),
    "price": ("单价", "price"),
}


def _import_column_map(header_row: tuple | list) -> dict[str, int] | None:
    """Map field name -> column index. Returns None if header row is unusable."""
    headers = [str(c or "").strip() for c in header_row]
    if not any(headers):
        return None
    col_map: dict[str, int] = {}
    lower_cells = [h.lower() for h in headers]
    for field, aliases in IMPORT_HEADER_ALIASES.items():
        for j, h in enumerate(headers):
            if not h:
                continue
            if h in aliases or h.lower() in {a.lower() for a in aliases}:
                col_map[field] = j
                break
        # English-only alias match
        if field not in col_map:
            for j, low in enumerate(lower_cells):
                if low in {a.lower() for a in aliases if a.isascii()}:
                    col_map[field] = j
                    break
    required = ("name", "category", "color", "warehouse")
    if not all(k in col_map for k in required):
        return None
    return col_map


def _cell_str(row: tuple | list, col_map: dict[str, int], key: str, default: str = "") -> str:
    if key not in col_map:
        return default
    j = col_map[key]
    if j >= len(row):
        return default
    v = row[j]
    if v is None:
        return default
    return str(v).strip()


def parse_product_import_rows(raw: bytes, filename: str) -> tuple[list[dict[str, object]], list[str]]:
    """
    Parse .xlsx or .csv into row dicts with keys: name, category, color, warehouse_name, quantity, price.
    Returns (rows, fatal_errors). If fatal_errors non-empty, rows may be empty.
    """
    fatal: list[str] = []
    name_lower = (filename or "").lower()
    rows_values: list[tuple] = []

    if name_lower.endswith(".csv"):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = raw.decode("gbk")
            except UnicodeDecodeError:
                return [], ["无法解码 CSV，请使用 UTF-8 或 GBK。"]
        reader = csv.reader(StringIO(text))
        rows_values = [tuple(r) for r in reader]
    elif name_lower.endswith(".xlsx"):
        try:
            wb = load_workbook(BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            rows_values = [tuple(c.value for c in row) for row in ws.iter_rows()]
            wb.close()
        except Exception as exc:  # noqa: BLE001
            return [], [f"无法读取 Excel：{exc}"]
    else:
        return [], ["仅支持 .xlsx 或 .csv 文件。"]

    if not rows_values:
        return [], ["文件中没有数据。"]

    col_map = _import_column_map(rows_values[0])
    if not col_map:
        return [], [
            "第一行须为表头，且至少包含列：名称、分类、颜色、仓库（可用英文 name, category, color, warehouse）。"
        ]

    out: list[dict[str, object]] = []
    for line_no, row in enumerate(rows_values[1:], start=2):
        if not any(str(c or "").strip() for c in row):
            continue
        name = _cell_str(row, col_map, "name")
        category = _cell_str(row, col_map, "category")
        color = _cell_str(row, col_map, "color")
        warehouse_name = _cell_str(row, col_map, "warehouse")
        qty_raw = _cell_str(row, col_map, "quantity", "0")
        price_raw = _cell_str(row, col_map, "price", "0")
        if not name and not category and not color and not warehouse_name:
            continue
        if not name or not category or not color or not warehouse_name:
            fatal.append(f"第 {line_no} 行：名称、分类、颜色、仓库均不能为空。")
            continue
        try:
            quantity_val = int(float(qty_raw)) if qty_raw else 0
            price_val = float(price_raw) if price_raw else 0.0
        except ValueError:
            fatal.append(f"第 {line_no} 行：库存或单价格式不正确。")
            continue
        if quantity_val < 0 or price_val < 0:
            fatal.append(f"第 {line_no} 行：库存和单价须为非负数。")
            continue
        out.append(
            {
                "name": name,
                "category": category,
                "color": color,
                "warehouse_name": warehouse_name,
                "quantity": quantity_val,
                "price": price_val,
            }
        )
    return out, fatal


@app.context_processor
def inject_auth_user():
    return {
        "current_user": {
            "id": session.get("user_id"),
            "username": session.get("username"),
            "is_admin": bool(session.get("is_admin")),
        },
        "registration_open": registration_allowed(),
    }


@app.get("/login")
def login():
    if session.get("user_id"):
        return redirect(url_for("index"))
    return render_template("login.html")


@app.post("/login")
def login_submit():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()

    if not username or not password:
        flash("用户名和密码不能为空。", "danger")
        return redirect(url_for("login"))

    with closing(get_db()) as conn:
        user = conn.execute(
            "SELECT id, username, password_hash, is_admin FROM users WHERE username = ?",
            (username,),
        ).fetchone()

    if not user or not check_password_hash(user["password_hash"], password):
        flash("用户名或密码错误。", "danger")
        return redirect(url_for("login"))

    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["is_admin"] = bool(user["is_admin"])
    flash("登录成功。", "success")
    return redirect(url_for("index"))


@app.get("/register")
def register():
    if session.get("user_id"):
        return redirect(url_for("index"))
    return render_template("register.html")


@app.post("/register")
def register_submit():
    if not registration_allowed():
        flash("当前未开放自助注册，请联系管理员。", "danger")
        return redirect(url_for("login"))

    invite = request.form.get("invite_code", "")
    if not verify_invite_code(invite, get_registration_invite_code()):
        flash("注册授权码不正确或为空。", "danger")
        return redirect(url_for("register"))

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    if len(username) < 3:
        flash("用户名至少 3 个字符。", "danger")
        return redirect(url_for("register"))
    if len(password) < 6:
        flash("密码至少 6 个字符。", "danger")
        return redirect(url_for("register"))
    if password != confirm_password:
        flash("两次输入的密码不一致。", "danger")
        return redirect(url_for("register"))

    with closing(get_db()) as conn:
        try:
            conn.execute(
                """
                INSERT INTO users (username, password_hash, created_at, is_admin)
                VALUES (?, ?, ?, 0)
                """,
                (username, generate_password_hash(password), now_iso()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            flash("用户名已存在，请换一个。", "danger")
            return redirect(url_for("register"))

    flash("注册成功，请登录。", "success")
    return redirect(url_for("login"))


@app.post("/logout")
def logout():
    session.clear()
    flash("已退出登录。", "success")
    return redirect(url_for("login"))


@app.get("/change-password")
@login_required
def change_password():
    return render_template("change_password.html")


@app.post("/change-password")
@login_required
def change_password_submit():
    current_password = request.form.get("current_password", "").strip()
    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    if not current_password or not new_password or not confirm_password:
        flash("请填写完整信息。", "danger")
        return redirect(url_for("change_password"))
    if len(new_password) < 6:
        flash("新密码至少 6 个字符。", "danger")
        return redirect(url_for("change_password"))
    if new_password != confirm_password:
        flash("两次输入的新密码不一致。", "danger")
        return redirect(url_for("change_password"))

    with closing(get_db()) as conn:
        user = conn.execute(
            "SELECT id, password_hash FROM users WHERE id = ?",
            (session.get("user_id"),),
        ).fetchone()
        if not user:
            session.clear()
            flash("用户不存在，请重新登录。", "danger")
            return redirect(url_for("login"))
        if not check_password_hash(user["password_hash"], current_password):
            flash("当前密码错误。", "danger")
            return redirect(url_for("change_password"))

        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), user["id"]),
        )
        conn.commit()

    flash("密码修改成功，请重新登录。", "success")
    session.clear()
    return redirect(url_for("login"))


@app.route("/admin/authorize-user", methods=["GET", "POST"])
@login_required
@admin_required
def authorize_user():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()

        if len(username) < 3:
            flash("用户名至少 3 个字符。", "danger")
            return redirect(url_for("authorize_user"))
        if len(password) < 6:
            flash("密码至少 6 个字符。", "danger")
            return redirect(url_for("authorize_user"))
        if password != confirm_password:
            flash("两次输入的密码不一致。", "danger")
            return redirect(url_for("authorize_user"))

        with closing(get_db()) as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO users (username, password_hash, created_at, is_admin)
                    VALUES (?, ?, ?, 0)
                    """,
                    (username, generate_password_hash(password), now_iso()),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                flash("用户名已存在。", "danger")
                return redirect(url_for("authorize_user"))

        flash(
            f"已创建用户「{username}」。请将账号与初始密码告知对方，并建议首次登录后在「修改密码」中更换。",
            "success",
        )
        return redirect(url_for("authorize_user"))

    return render_template("authorize_user.html")


@app.get("/")
@login_required
def index():
    q = request.args.get("q", "").strip()
    warehouse = request.args.get("warehouse", "").strip()
    with closing(get_db()) as conn:
        where_parts = []
        params: list[str] = []
        if q:
            where_parts.append("(name LIKE ? OR category LIKE ? OR color LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        if warehouse:
            where_parts.append("warehouse_name = ?")
            params.append(warehouse)
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        products = conn.execute(
            f"SELECT * FROM products {where_sql} ORDER BY updated_at DESC",
            params,
        ).fetchall()
        warehouse_options = get_warehouse_options(conn)
    return render_template(
        "index.html",
        products=products,
        q=q,
        warehouse=warehouse,
        warehouse_options=warehouse_options,
    )


@app.get("/products/new")
@login_required
def new_product():
    copy_id = request.args.get("copy_id", type=int)
    prefill = None
    with closing(get_db()) as conn:
        warehouse_options = get_warehouse_options(conn)
        if copy_id:
            row = conn.execute(
                "SELECT * FROM products WHERE id = ?", (copy_id,)
            ).fetchone()
            if row:
                prefill = {k: row[k] for k in row.keys()}
    return render_template(
        "form.html",
        product=None,
        prefill=prefill,
        warehouse_options=warehouse_options,
    )


@app.post("/products")
@login_required
def create_product():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "").strip()
    color = request.form.get("color", "").strip()
    warehouse_selected = request.form.get("warehouse_name", "").strip()
    warehouse_custom = request.form.get("warehouse_custom", "").strip()
    quantity = request.form.get("quantity", "0").strip()
    price = request.form.get("price", "0").strip()

    if not name or not category or not color:
        flash("名称、分类、颜色不能为空。", "danger")
        return redirect(url_for("new_product"))
    warehouse_name, err_msg = resolve_warehouse_name(warehouse_selected, warehouse_custom)
    if err_msg:
        flash(err_msg, "danger")
        return redirect(url_for("new_product"))

    try:
        quantity_val = int(quantity)
        price_val = float(price)
        if quantity_val < 0 or price_val < 0:
            raise ValueError
    except ValueError:
        flash("库存和单价必须是非负数。", "danger")
        return redirect(url_for("new_product"))

    with closing(get_db()) as conn:
        try:
            conn.execute(
                """
                INSERT INTO products
                (name, sku, category, color, size, warehouse_name, quantity, price, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    generate_internal_sku(),
                    category,
                    color,
                    "",
                    warehouse_name,
                    quantity_val,
                    price_val,
                    now_iso(),
                ),
            )
            conn.execute(
                "INSERT OR IGNORE INTO warehouses (name, created_at) VALUES (?, ?)",
                (warehouse_name, now_iso()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            flash("SKU 已存在，请使用唯一 SKU。", "danger")
            return redirect(url_for("new_product"))

    flash("商品已添加。", "success")
    return redirect(url_for("index"))


@app.get("/products/import/template")
@login_required
def import_products_template():
    """下载批量导入用 Excel 模板（表头 + 示例行）。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "商品导入"
    sheet.append(["名称", "分类", "颜色", "仓库", "库存", "单价"])
    sheet.append(["示例商品A", "上衣", "红色", "主仓", 10, 99.0])
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return send_file(
        stream,
        as_attachment=True,
        download_name="商品批量导入模板.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/products/import")
@login_required
def import_products_form():
    return render_template("import_products.html")


@app.post("/products/import")
@login_required
def import_products_submit():
    upload = request.files.get("file")
    if not upload or not upload.filename:
        flash("请选择要上传的文件。", "danger")
        return redirect(url_for("import_products_form"))
    raw = upload.read()
    if len(raw) > 5 * 1024 * 1024:
        flash("文件过大（单文件不超过 5MB）。", "danger")
        return redirect(url_for("import_products_form"))

    rows, parse_issues = parse_product_import_rows(raw, upload.filename)
    if not rows:
        for msg in parse_issues[:25]:
            flash(msg, "danger")
        if len(parse_issues) > 25:
            flash(f"… 另有 {len(parse_issues) - 25} 条提示未显示。", "warning")
        if not parse_issues:
            flash("没有可导入的数据行。", "warning")
        return redirect(url_for("import_products_form"))

    inserted = 0
    row_errors: list[str] = []
    with closing(get_db()) as conn:
        for rec in rows:
            wn = str(rec["warehouse_name"]).strip()
            if len(wn) > 50:
                row_errors.append(f'「{rec["name"]}」：仓库名称不能超过 50 个字符。')
                continue
            try:
                conn.execute(
                    """
                    INSERT INTO products
                    (name, sku, category, color, size, warehouse_name, quantity, price, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["name"],
                        generate_internal_sku(),
                        rec["category"],
                        rec["color"],
                        "",
                        wn,
                        int(rec["quantity"]),
                        float(rec["price"]),
                        now_iso(),
                    ),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO warehouses (name, created_at) VALUES (?, ?)",
                    (wn, now_iso()),
                )
                inserted += 1
            except sqlite3.IntegrityError:
                row_errors.append(f'「{rec["name"]}」：写入失败（请重试或检查数据）。')
        conn.commit()

    if inserted:
        flash(f"成功导入 {inserted} 条商品。", "success")
    else:
        flash("未能写入任何商品，请检查文件内容。", "danger")
    for msg in parse_issues[:15]:
        flash(msg, "warning")
    if len(parse_issues) > 15:
        flash(f"导入过程中另有 {len(parse_issues) - 15} 行被跳过（见上方提示）。", "warning")
    for msg in row_errors[:15]:
        flash(msg, "warning")
    if len(row_errors) > 15:
        flash(f"另有 {len(row_errors) - 15} 条写入问题未显示。", "warning")
    return redirect(url_for("index"))


@app.get("/products/<int:product_id>/edit")
@login_required
def edit_product(product_id: int):
    with closing(get_db()) as conn:
        product = conn.execute(
            "SELECT * FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        warehouse_options = get_warehouse_options(conn)
    if not product:
        flash("商品不存在。", "danger")
        return redirect(url_for("index"))
    return render_template(
        "form.html", product=product, prefill=None, warehouse_options=warehouse_options
    )


@app.post("/products/<int:product_id>/update")
@login_required
def update_product(product_id: int):
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "").strip()
    color = request.form.get("color", "").strip()
    warehouse_selected = request.form.get("warehouse_name", "").strip()
    warehouse_custom = request.form.get("warehouse_custom", "").strip()
    quantity = request.form.get("quantity", "0").strip()
    price = request.form.get("price", "0").strip()

    if not name or not category or not color:
        flash("名称、分类、颜色不能为空。", "danger")
        return redirect(url_for("edit_product", product_id=product_id))
    warehouse_name, err_msg = resolve_warehouse_name(warehouse_selected, warehouse_custom)
    if err_msg:
        flash(err_msg, "danger")
        return redirect(url_for("edit_product", product_id=product_id))

    try:
        quantity_val = int(quantity)
        price_val = float(price)
        if quantity_val < 0 or price_val < 0:
            raise ValueError
    except ValueError:
        flash("库存和单价必须是非负数。", "danger")
        return redirect(url_for("edit_product", product_id=product_id))

    with closing(get_db()) as conn:
        try:
            old_product = conn.execute(
                "SELECT * FROM products WHERE id = ?", (product_id,)
            ).fetchone()
            if not old_product:
                flash("商品不存在。", "danger")
                return redirect(url_for("index"))

            cursor = conn.execute(
                """
                UPDATE products
                SET name = ?, category = ?, color = ?, size = ?, warehouse_name = ?, quantity = ?, price = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    category,
                    color,
                    "",
                    warehouse_name,
                    quantity_val,
                    price_val,
                    now_iso(),
                    product_id,
                ),
            )
            conn.execute(
                "INSERT OR IGNORE INTO warehouses (name, created_at) VALUES (?, ?)",
                (warehouse_name, now_iso()),
            )
            cleanup_empty_warehouses(conn)
            conn.commit()
            if cursor.rowcount == 0:
                flash("商品不存在。", "danger")
                return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("SKU 已存在，请使用唯一 SKU。", "danger")
            return redirect(url_for("edit_product", product_id=product_id))

    flash("商品已更新。", "success")
    return redirect(url_for("index"))


@app.post("/products/<int:product_id>/delete")
@login_required
def delete_product(product_id: int):
    with closing(get_db()) as conn:
        cursor = conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
        cleanup_empty_warehouses(conn)
        conn.commit()
    if cursor.rowcount == 0:
        flash("商品不存在。", "danger")
    else:
        flash("商品已删除。", "success")
    return redirect(url_for("index"))


@app.post("/products/<int:product_id>/movement")
@login_required
def add_movement(product_id: int):
    amount_raw = request.form.get("change_amount", "0").strip()
    note = request.form.get("note", "").strip()
    try:
        amount = int(amount_raw)
    except ValueError:
        flash("变动数量必须是整数。", "danger")
        return redirect(url_for("index"))

    if amount == 0:
        flash("变动数量不能为 0。", "danger")
        return redirect(url_for("index"))

    with closing(get_db()) as conn:
        product = conn.execute(
            "SELECT id, quantity FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if not product:
            flash("商品不存在。", "danger")
            return redirect(url_for("index"))

        new_qty = product["quantity"] + amount
        if new_qty < 0:
            flash("库存不足，无法扣减。", "danger")
            return redirect(url_for("index"))

        conn.execute(
            "UPDATE products SET quantity = ?, updated_at = ? WHERE id = ?",
            (new_qty, now_iso(), product_id),
        )
        conn.execute(
            """
            INSERT INTO movements
            (product_id, change_amount, note, created_at, sale_unit_price, sale_total_amount)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (product_id, amount, note, now_iso(), None, None),
        )
        conn.commit()

    flash("库存变动已记录。", "success")
    return redirect(url_for("index"))


@app.post("/products/<int:product_id>/sale")
@login_required
def sell_product(product_id: int):
    amount_raw = request.form.get("sell_amount", "0").strip()
    sale_price_raw = request.form.get("sell_price", "0").strip()
    note = "销售出库"

    try:
        amount = int(amount_raw)
    except ValueError:
        flash("销售数量必须是整数。", "danger")
        return redirect(url_for("index"))

    if amount <= 0:
        flash("销售数量必须大于 0。", "danger")
        return redirect(url_for("index"))
    try:
        sale_unit_price = float(sale_price_raw)
    except ValueError:
        flash("卖出单价必须是数字。", "danger")
        return redirect(url_for("index"))
    if sale_unit_price < 0:
        flash("卖出单价不能小于 0。", "danger")
        return redirect(url_for("index"))

    with closing(get_db()) as conn:
        product = conn.execute(
            "SELECT id, quantity FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if not product:
            flash("商品不存在。", "danger")
            return redirect(url_for("index"))

        new_qty = product["quantity"] - amount
        if new_qty < 0:
            flash("库存不足，无法完成销售。", "danger")
            return redirect(url_for("index"))

        conn.execute(
            "UPDATE products SET quantity = ?, updated_at = ? WHERE id = ?",
            (new_qty, now_iso(), product_id),
        )
        conn.execute(
            """
            INSERT INTO movements
            (product_id, change_amount, note, created_at, sale_unit_price, sale_total_amount)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (product_id, -amount, note, now_iso(), sale_unit_price, sale_unit_price * amount),
        )
        conn.commit()

    flash("销售已记录。", "success")
    return redirect(url_for("index"))


@app.post("/products/<int:product_id>/sale-return")
@login_required
def sale_return_product(product_id: int):
    amount_raw = request.form.get("return_amount", "0").strip()
    return_price_raw = request.form.get("return_price", "0").strip()
    note = "销售退货"

    try:
        amount = int(amount_raw)
    except ValueError:
        flash("退货数量必须是整数。", "danger")
        return redirect(url_for("index"))

    if amount <= 0:
        flash("退货数量必须大于 0。", "danger")
        return redirect(url_for("index"))
    try:
        unit_price = float(return_price_raw)
    except ValueError:
        flash("退货单价必须是数字。", "danger")
        return redirect(url_for("index"))
    if unit_price < 0:
        flash("退货单价不能小于 0。", "danger")
        return redirect(url_for("index"))

    with closing(get_db()) as conn:
        product = conn.execute(
            "SELECT id, quantity FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if not product:
            flash("商品不存在。", "danger")
            return redirect(url_for("index"))

        new_qty = product["quantity"] + amount

        conn.execute(
            "UPDATE products SET quantity = ?, updated_at = ? WHERE id = ?",
            (new_qty, now_iso(), product_id),
        )
        conn.execute(
            """
            INSERT INTO movements
            (product_id, change_amount, note, created_at, sale_unit_price, sale_total_amount)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (product_id, amount, note, now_iso(), unit_price, unit_price * amount),
        )
        conn.commit()

    flash("销售退货已记录。", "success")
    return redirect(url_for("index"))


@app.get("/movements")
@login_required
def movement_list():
    start_date_raw = request.args.get("start_date", "")
    end_date_raw = request.args.get("end_date", "")
    note_type_raw = request.args.get("note_type", "").strip()
    warehouse_raw = request.args.get("warehouse", "").strip()
    try:
        start_date, end_date = normalize_date_range(start_date_raw, end_date_raw)
    except ValueError:
        flash("筛选条件不正确，请重新选择。", "danger")
        return redirect(url_for("movement_list"))
    note_type = note_type_raw
    warehouse = warehouse_raw

    conditions = []
    params: list[str] = []
    if start_date:
        conditions.append("m.created_at >= ?")
        params.append(f"{start_date} 00:00:00")
    if end_date:
        conditions.append("m.created_at <= ?")
        params.append(f"{end_date} 23:59:59")
    if note_type:
        conditions.append("m.note = ?")
        params.append(note_type)
    if warehouse:
        conditions.append("p.warehouse_name = ?")
        params.append(warehouse)

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with closing(get_db()) as conn:
        note_options = [
            row["note"]
            for row in conn.execute(
                """
                SELECT DISTINCT note
                FROM movements
                WHERE note IS NOT NULL AND TRIM(note) != ''
                ORDER BY note
                """
            ).fetchall()
        ]
        warehouse_options = get_warehouse_options(conn)
        rows = conn.execute(
            f"""
            SELECT
                m.id,
                p.name,
                p.warehouse_name,
                m.change_amount,
                m.note,
                m.created_at,
                m.sale_unit_price,
                m.sale_total_amount
            FROM movements m
            JOIN products p ON p.id = m.product_id
            {where_sql}
            ORDER BY m.created_at DESC
            """,
            params,
        ).fetchall()
    return render_template(
        "movements.html",
        rows=rows,
        start_date=start_date,
        end_date=end_date,
        note_type=note_type,
        note_options=note_options,
        warehouse=warehouse,
        warehouse_options=warehouse_options,
    )


@app.get("/products/export")
@login_required
def export_products_excel():
    q = request.args.get("q", "").strip()
    warehouse = request.args.get("warehouse", "").strip()

    with closing(get_db()) as conn:
        where_parts = []
        params: list[str] = []
        if q:
            where_parts.append("(name LIKE ? OR category LIKE ? OR color LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
        if warehouse:
            where_parts.append("warehouse_name = ?")
            params.append(warehouse)
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        products = conn.execute(
            f"SELECT * FROM products {where_sql} ORDER BY updated_at DESC",
            params,
        ).fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "商品库存"
    sheet.append(["ID", "名称", "分类", "颜色", "仓库", "库存", "单价", "更新时间"])

    for p in products:
        sheet.append(
            [
                p["id"],
                p["name"],
                p["category"],
                p["color"],
                p["warehouse_name"],
                p["quantity"],
                p["price"],
                p["updated_at"],
            ]
        )

    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)

    filename = f"inventory_products_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        stream,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.get("/movements/export")
@login_required
def export_movements_excel():
    start_date_raw = request.args.get("start_date", "")
    end_date_raw = request.args.get("end_date", "")
    note_type_raw = request.args.get("note_type", "").strip()
    warehouse_raw = request.args.get("warehouse", "").strip()
    try:
        start_date, end_date = normalize_date_range(start_date_raw, end_date_raw)
    except ValueError:
        flash("筛选条件不正确，请重新选择。", "danger")
        return redirect(url_for("movement_list"))
    note_type = note_type_raw
    warehouse = warehouse_raw

    conditions = []
    params: list[str] = []
    if start_date:
        conditions.append("m.created_at >= ?")
        params.append(f"{start_date} 00:00:00")
    if end_date:
        conditions.append("m.created_at <= ?")
        params.append(f"{end_date} 23:59:59")
    if note_type:
        conditions.append("m.note = ?")
        params.append(note_type)
    if warehouse:
        conditions.append("p.warehouse_name = ?")
        params.append(warehouse)

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

    with closing(get_db()) as conn:
        rows = conn.execute(
            f"""
            SELECT
                m.id,
                p.name,
                p.warehouse_name,
                m.change_amount,
                m.note,
                m.created_at,
                m.sale_unit_price,
                m.sale_total_amount
            FROM movements m
            JOIN products p ON p.id = m.product_id
            {where_sql}
            ORDER BY m.created_at DESC
            """,
            params,
        ).fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "库存变动记录"
    sheet.append(
        ["ID", "商品名", "仓库", "变动数量", "卖出单价", "销售金额", "备注", "时间"]
    )

    for row in rows:
        sheet.append(
            [
                row["id"],
                row["name"],
                row["warehouse_name"],
                row["change_amount"],
                row["sale_unit_price"] if row["sale_unit_price"] is not None else "",
                row["sale_total_amount"] if row["sale_total_amount"] is not None else "",
                row["note"] or "",
                row["created_at"],
            ]
        )

    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)

    filename = f"inventory_movements_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(
        stream,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


if __name__ == "__main__":
    init_db()
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "10000"))
    debug = os.getenv("FLASK_DEBUG", "1") == "1"
    app.run(host=host, port=port, debug=debug)
