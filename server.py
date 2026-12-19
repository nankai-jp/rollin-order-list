import os
import csv
import json
import urllib.parse
import re
import sqlite3
import shutil
import io
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(os.environ.get("PORT", 8000))
CSV_FILENAME = "注文リスト.csv"
BASE_FOLDER_NAME = os.environ.get("BASE_FOLDER_PATH", "注文リスト管理")
DATABASE_FILE = os.environ.get("DATABASE_PATH", "database.db")
ADMIN_PASSWORD = "rollin-admin"

DISPLAY_HEADERS = [
    '＃', 'ボディ\nタイプ', '品番', '商品名', 'ボディカラー', 'デザイン',
    '販売価格', '卸価格',
    'XS(Std)', 'S(Std)', 'M(Std)', 'L(Std)', 'XL(Std)', 'XXL(Std)',
    'XS(BD)', 'S(BD)', 'M(BD)', 'L(BD)', 'XL(BD)', 'XXL(BD)',
    '金額計'
]
VALID_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}

IS_DATABASE_FALLBACK = False
DATABASE_ERROR_MESSAGE = ""

def init_db():
    global DATABASE_FILE, IS_DATABASE_FALLBACK, DATABASE_ERROR_MESSAGE
    print(f"Initializing database at: {DATABASE_FILE}")
    
    db_dir = os.path.dirname(DATABASE_FILE)
    if db_dir and not os.path.exists(db_dir):
        try:
            print(f"Creating database directory: {db_dir}")
            os.makedirs(db_dir, exist_ok=True)
        except Exception as e:
            print(f"WARNING: Failed to create database directory {db_dir}: {str(e)}")
            print("Falling back to local database.db")
            DATABASE_FILE = "database.db"
            IS_DATABASE_FALLBACK = True
            DATABASE_ERROR_MESSAGE = f"Directory creation failed ({db_dir}): {str(e)}"

    try:
        conn = sqlite3.connect(DATABASE_FILE)
    except Exception as e:
        print(f"WARNING: Failed to connect to database at {DATABASE_FILE}: {str(e)}")
        print("Falling back to local database.db")
        DATABASE_FILE = "database.db"
        IS_DATABASE_FALLBACK = True
        DATABASE_ERROR_MESSAGE = f"DB connection failed ({DATABASE_FILE}): {str(e)}"
        conn = sqlite3.connect(DATABASE_FILE)

    try:
        cursor = conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT UNIQUE NOT NULL,
            company_name TEXT NOT NULL,
            contact_name TEXT NOT NULL,
            phone_number TEXT NOT NULL,
            total_quantity INTEGER NOT NULL,
            total_amount REAL NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            body TEXT NOT NULL,
            design TEXT NOT NULL,
            wholesale_price REAL NOT NULL,
            qty_xs_std INTEGER DEFAULT 0,
            qty_s_std INTEGER DEFAULT 0,
            qty_m_std INTEGER DEFAULT 0,
            qty_l_std INTEGER DEFAULT 0,
            qty_xl_std INTEGER DEFAULT 0,
            qty_xxl_std INTEGER DEFAULT 0,
            qty_xs_bd INTEGER DEFAULT 0,
            qty_s_bd INTEGER DEFAULT 0,
            qty_m_bd INTEGER DEFAULT 0,
            qty_l_bd INTEGER DEFAULT 0,
            qty_xl_bd INTEGER DEFAULT 0,
            qty_xxl_bd INTEGER DEFAULT 0,
            subtotal_amount REAL NOT NULL,
            FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS maker_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            maker_order_number TEXT UNIQUE NOT NULL,
            source_order_number TEXT,
            total_quantity INTEGER NOT NULL,
            status TEXT DEFAULT '発注済',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS maker_order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            maker_order_id INTEGER NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            body TEXT NOT NULL,
            design TEXT NOT NULL,
            qty_xs_std INTEGER DEFAULT 0,
            qty_s_std INTEGER DEFAULT 0,
            qty_m_std INTEGER DEFAULT 0,
            qty_l_std INTEGER DEFAULT 0,
            qty_xl_std INTEGER DEFAULT 0,
            qty_xxl_std INTEGER DEFAULT 0,
            qty_xs_bd INTEGER DEFAULT 0,
            qty_s_bd INTEGER DEFAULT 0,
            qty_m_bd INTEGER DEFAULT 0,
            qty_l_bd INTEGER DEFAULT 0,
            qty_xl_bd INTEGER DEFAULT 0,
            qty_xxl_bd INTEGER DEFAULT 0,
            FOREIGN KEY (maker_order_id) REFERENCES maker_orders(id) ON DELETE CASCADE
        )
        """)
        conn.commit()
        
        # Ensure body_color column exists in maker_order_items
        try:
            cursor.execute("ALTER TABLE maker_order_items ADD COLUMN body_color TEXT DEFAULT ''")
            conn.commit()
        except sqlite3.OperationalError:
            # Column already exists
            pass

        # Ensure qty_xs_std and qty_xs_bd columns exist in order_items
        for col in ["qty_xs_std", "qty_xs_bd"]:
            try:
                cursor.execute(f"ALTER TABLE order_items ADD COLUMN {col} INTEGER DEFAULT 0")
                conn.commit()
            except sqlite3.OperationalError:
                pass
                
        # Ensure qty_xs_std and qty_xs_bd columns exist in maker_order_items
        for col in ["qty_xs_std", "qty_xs_bd"]:
            try:
                cursor.execute(f"ALTER TABLE maker_order_items ADD COLUMN {col} INTEGER DEFAULT 0")
                conn.commit()
            except sqlite3.OperationalError:
                pass
            
        # Create makers table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS makers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            maker_code TEXT UNIQUE NOT NULL,
            maker_name TEXT NOT NULL,
            password TEXT UNIQUE NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.commit()

        # Add maker_id to maker_orders
        try:
            cursor.execute("ALTER TABLE maker_orders ADD COLUMN maker_id INTEGER REFERENCES makers(id)")
            conn.commit()
        except sqlite3.OperationalError:
            # Column already exists
            pass

        # Seed default maker if empty
        cursor.execute("SELECT count(*) FROM makers")
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
            INSERT INTO makers (maker_code, maker_name, password)
            VALUES ('DEFAULT', 'デフォルト業者', 'rollin-maker')
            """)
            conn.commit()

        # Update maker_orders with NULL maker_id to point to the default maker
        cursor.execute("SELECT id FROM makers WHERE maker_code = 'DEFAULT'")
        default_maker_id = cursor.fetchone()[0]
        cursor.execute("UPDATE maker_orders SET maker_id = ? WHERE maker_id IS NULL", (default_maker_id,))
        conn.commit()

        # Create products master table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_number TEXT NOT NULL,
            category TEXT NOT NULL,
            product_code TEXT NOT NULL,
            product_name TEXT NOT NULL,
            body_color TEXT NOT NULL,
            design TEXT NOT NULL,
            retail_price REAL NOT NULL DEFAULT 0,
            wholesale_price REAL NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_visible INTEGER NOT NULL DEFAULT 1,
            deleted_images TEXT DEFAULT '[]',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.commit()

        try:
            cursor.execute("ALTER TABLE products ADD COLUMN deleted_images TEXT DEFAULT '[]'")
            conn.commit()
        except sqlite3.OperationalError:
            pass

        # Seed products from CSV if empty
        cursor.execute("SELECT count(*) FROM products")
        if cursor.fetchone()[0] == 0 and os.path.exists(CSV_FILENAME):
            try:
                with open(CSV_FILENAME, mode='r', encoding='cp932') as f:
                    csv_rows = list(csv.reader(f))
                if len(csv_rows) > 6:
                    header = csv_rows[5]
                    p_idx = header.index("品番")
                    n_idx = header.index("商品名")
                    sort_seq = 1
                    for r in csv_rows[6:]:
                        if len(r) <= max(p_idx, n_idx):
                            continue
                        p_val = r[p_idx].strip()
                        n_val = r[n_idx].strip()
                        if not p_val or not n_val:
                            continue
                        item_no = r[0].strip() if len(r) > 0 else str(sort_seq)
                        cat_val = r[1].strip() if len(r) > 1 else ""
                        b_val = r[4].strip() if len(r) > 4 else ""
                        d_val = r[5].strip() if len(r) > 5 else ""
                        try:
                            retail_val = float(r[6].strip()) if len(r) > 6 and r[6].strip() else 0.0
                        except ValueError:
                            retail_val = 0.0
                        try:
                            wholesale_val = float(r[7].strip()) if len(r) > 7 and r[7].strip() else 0.0
                        except ValueError:
                            wholesale_val = 0.0
                        cursor.execute("""
                        INSERT INTO products (
                            item_number, category, product_code, product_name,
                            body_color, design, retail_price, wholesale_price,
                            sort_order, is_visible, deleted_images
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, '[]')
                        """, (item_no, cat_val, p_val, n_val, b_val, d_val, retail_val, wholesale_val, sort_seq))
                        sort_seq += 1
                    conn.commit()
                    print(f"Seeded {sort_seq - 1} products from {CSV_FILENAME}.")
            except Exception as e:
                print(f"WARNING: Failed to seed products from CSV: {str(e)}")
            
        conn.close()
        print("Database initialization successful.")
    except Exception as e:
        print(f"CRITICAL: Database initialization failed: {str(e)}")
        raise e

def natural_sort_key(s):
    return [int(text) if text.isdigit() else text.lower() for text in re.split(r'(\d+)', s)]

def clean_folder_name(name):
    replace_dict = {
        '\\': '￥',
        '/': '／',
        ':': '：',
        '*': '＊',
        '?': '？',
        '"': '”',
        '<': '＜',
        '>': '＞',
        '|': '｜'
    }
    for char, replacement in replace_dict.items():
        name = name.replace(char, replacement)
    return name.strip().strip('.')

def find_product_folder(base_dir, product_code, product_name=None):
    if not base_dir or not product_code or not os.path.exists(base_dir):
        return None
    product_code_clean = product_code.strip().replace(" ", "").lower()
    prefix = product_code_clean + "_"
    
    if product_name:
        product_name_clean = product_name.strip().replace(" ", "").replace("\u3000", "").lower()
        for item in os.listdir(base_dir):
            if os.path.isdir(os.path.join(base_dir, item)):
                item_clean = item.replace(" ", "").replace("\u3000", "").lower()
                if item_clean.startswith(prefix) and (product_name_clean in item_clean or item_clean.endswith(product_name_clean)):
                    return item

    for item in os.listdir(base_dir):
        if os.path.isdir(os.path.join(base_dir, item)):
            item_clean = item.replace(" ", "").lower()
            if item_clean.startswith(prefix) or item_clean == product_code_clean:
                return item
    return None

def format_price_str(val):
    if val is None:
        return "0"
    try:
        fval = float(val)
        return str(int(fval)) if fval == int(fval) else str(fval)
    except (ValueError, TypeError):
        return str(val)

def parse_deleted_images(raw):
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:
        return []

def scan_product_assets(product_code, product_name, body_color, design, deleted_images=None):
    """Scan persistent and local asset directories for product images and print files."""
    if not product_code or not product_name:
        return [], []
    deleted_set = set(deleted_images or [])
    cleaned_b = clean_folder_name(body_color or "")
    cleaned_d = clean_folder_name(design or "")
    subfolder_name = f"{cleaned_b}_{cleaned_d}"

    folder_persistent = find_product_folder(BASE_FOLDER_NAME, product_code, product_name)
    folder_local = find_product_folder("注文リスト管理", product_code, product_name)

    path_persistent = os.path.join(BASE_FOLDER_NAME, folder_persistent, subfolder_name) if folder_persistent else None
    path_local = os.path.join("注文リスト管理", folder_local, subfolder_name) if folder_local else None

    scanned_images = set()
    scanned_prints = set()
    for folder_path in [path_persistent, path_local]:
        if folder_path and os.path.exists(folder_path) and os.path.isdir(folder_path):
            actual_parent = os.path.basename(os.path.dirname(folder_path))
            for item in sorted(os.listdir(folder_path), key=natural_sort_key):
                if item in deleted_set:
                    continue
                item_ext = os.path.splitext(item)[1].lower()
                if item_ext in VALID_IMAGE_EXTS:
                    scanned_images.add(f"/images/{actual_parent}/{subfolder_name}/{item}")
            print_folder = os.path.join(folder_path, "print")
            if os.path.exists(print_folder) and os.path.isdir(print_folder):
                for f in os.listdir(print_folder):
                    if os.path.isfile(os.path.join(print_folder, f)):
                        scanned_prints.add(f)

    return sorted(list(scanned_images), key=natural_sort_key), sorted(list(scanned_prints))

def resolve_persistent_product_subfolder(product_code, product_name, body_color, design):
    existing_folder = find_product_folder(BASE_FOLDER_NAME, product_code, product_name)
    if not existing_folder:
        existing_folder = find_product_folder("注文リスト管理", product_code, product_name)
    cleaned_n = clean_folder_name(product_name)
    cleaned_b = clean_folder_name(body_color)
    cleaned_d = clean_folder_name(design)
    folder_name = existing_folder if existing_folder else f"{product_code}_{cleaned_n}"
    subfolder_name = f"{cleaned_b}_{cleaned_d}"
    return folder_name, subfolder_name, os.path.join(BASE_FOLDER_NAME, folder_name, subfolder_name)

def migrate_product_assets_dir(old_code, old_name, old_body, old_design, new_code, new_name, new_body, new_design):
    """Preserve persistent and repo assets when a product's key attributes are edited."""
    if (old_code, old_name, old_body, old_design) == (new_code, new_name, new_body, new_design):
        return
    old_sub = f"{clean_folder_name(old_body)}_{clean_folder_name(old_design)}"
    new_sub = f"{clean_folder_name(new_body)}_{clean_folder_name(new_design)}"
    new_parent = f"{new_code}_{clean_folder_name(new_name)}"
    new_dir = os.path.join(BASE_FOLDER_NAME, new_parent, new_sub)

    sources = []
    p_old = find_product_folder(BASE_FOLDER_NAME, old_code, old_name)
    if p_old:
        sources.append((os.path.join(BASE_FOLDER_NAME, p_old, old_sub), True))
    l_old = find_product_folder("注文リスト管理", old_code, old_name)
    if l_old:
        local_dir = os.path.join("注文リスト管理", l_old, old_sub)
        if not sources or os.path.abspath(local_dir) != os.path.abspath(sources[0][0]):
            sources.append((local_dir, False))

    for src_dir, move_files in sources:
        if not os.path.exists(src_dir) or not os.path.isdir(src_dir):
            continue
        if os.path.abspath(src_dir) == os.path.abspath(new_dir):
            continue
        os.makedirs(new_dir, exist_ok=True)
        for item in os.listdir(src_dir):
            src_item = os.path.join(src_dir, item)
            dst_item = os.path.join(new_dir, item)
            if os.path.isdir(src_item):
                os.makedirs(dst_item, exist_ok=True)
                for sub_item in os.listdir(src_item):
                    s_sub = os.path.join(src_item, sub_item)
                    d_sub = os.path.join(dst_item, sub_item)
                    if os.path.isfile(s_sub) and not os.path.exists(d_sub):
                        shutil.move(s_sub, d_sub) if move_files else shutil.copy2(s_sub, d_sub)
            elif os.path.isfile(src_item) and not os.path.exists(dst_item):
                shutil.move(src_item, dst_item) if move_files else shutil.copy2(src_item, dst_item)

def get_product_name_from_master(product_code):
    if not product_code:
        return ""
    product_code = product_code.strip()
    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT product_name FROM products WHERE TRIM(product_code) = ? ORDER BY sort_order ASC, id ASC LIMIT 1", (product_code,))
        row = cursor.fetchone()
        conn.close()
        if row and row[0]:
            return row[0].strip()
    except Exception as e:
        print(f"Error reading DB for product name lookup: {e}")
    return ""

def get_original_body_color(product_code, preferred_body=None):
    if not product_code:
        return ""
    product_code = product_code.strip()
    if preferred_body:
        preferred_body = preferred_body.strip()
    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT body_color FROM products WHERE TRIM(product_code) = ? ORDER BY sort_order ASC, id ASC", (product_code,))
        db_colors = [r[0].strip() for r in cursor.fetchall() if r[0] and r[0].strip()]
        conn.close()
        if db_colors:
            if preferred_body and preferred_body in db_colors:
                return preferred_body
            return db_colors[0]
    except Exception as e:
        print(f"Error reading DB for body color lookup: {e}")

    if not os.path.exists(CSV_FILENAME):
        return ""
    try:
        with open(CSV_FILENAME, mode='r', encoding='cp932') as f:
            reader = csv.reader(f)
            rows = list(reader)
            if len(rows) > 6:
                header = rows[5]
                p_idx = header.index("品番")
                b_idx = 4
                if "ボディ" in header:
                    b_idx = header.index("ボディ")
                
                matched_colors = []
                for r in rows[6:]:
                    if len(r) > max(p_idx, b_idx) and r[p_idx].strip() == product_code:
                        color = r[b_idx].strip()
                        if color:
                            matched_colors.append(color)
                
                if not matched_colors:
                    return ""
                
                if preferred_body and preferred_body in matched_colors:
                    return preferred_body
                return matched_colors[0]
    except Exception as e:
        print(f"Error reading CSV for body color lookup: {e}")
    return ""

def parse_multipart_form(handler):
    content_type = handler.headers.get('Content-Type', '')
    if not content_type.startswith('multipart/form-data'):
        return None, "Content-Type must be multipart/form-data"
    content_length = int(handler.headers.get('Content-Length', 0))
    post_data = handler.rfile.read(content_length)
    boundary_match = re.search(r'boundary=([^;\s]+)', content_type)
    if not boundary_match:
        return None, "Boundary not found"
    boundary = boundary_match.group(1).strip('"').encode('utf-8')
    parts = post_data.split(b'--' + boundary)
    res = {}
    for part in parts:
        if not part or part in (b'\r\n', b'--\r\n', b'--'):
            continue
        if b'\r\n\r\n' not in part:
            continue
        headers_part, body_part = part.split(b'\r\n\r\n', 1)
        if body_part.endswith(b'\r\n'):
            body_part = body_part[:-2]
        headers_str = headers_part.decode('utf-8', errors='ignore')
        disp = re.search(r'Content-Disposition:\s*form-data;\s*name="([^"]+)"(?:;\s*filename="([^"]*)")?', headers_str, re.IGNORECASE)
        if disp:
            name = disp.group(1)
            filename = disp.group(2)
            if filename is not None and filename != "":
                res[name] = {"filename": filename, "content": body_part}
            else:
                res[name] = body_part.decode('utf-8', errors='ignore').strip()
    return res, None

class OrderManagerHandler(BaseHTTPRequestHandler):
    
    def log_message(self, format, *args):
        # 標準ログ出力を抑制してすっきりさせる（必要なら print を使う）
        pass

    def send_json(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))

    def send_file(self, file_path, content_type):
        if not os.path.exists(file_path) or os.path.isdir(file_path):
            self.send_error(404, "File not found")
            return
        
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        with open(file_path, 'rb') as f:
            self.wfile.write(f.read())

    def do_GET(self):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        
        # 静的ファイルの配信
        if path == '/' or path == '/index.html':
            self.send_file('index.html', 'text/html; charset=utf-8')
            return
        elif path == '/admin.html':
            self.send_file('admin.html', 'text/html; charset=utf-8')
            return
        elif path == '/admin.js':
            self.send_file('admin.js', 'application/javascript; charset=utf-8')
            return
        elif path == '/style.css':
            self.send_file('style.css', 'text/css; charset=utf-8')
            return
        elif path == '/app.js':
            self.send_file('app.js', 'application/javascript; charset=utf-8')
            return
        elif path == '/maker.html':
            self.send_file('maker.html', 'text/html; charset=utf-8')
            return
        elif path == '/maker.js':
            self.send_file('maker.js', 'application/javascript; charset=utf-8')
            return
            
        # 画像ファイルの配信 (/images/品番_商品名/画像名)
        elif path.startswith('/images/'):
            relative_path = urllib.parse.unquote(path[8:])  # '/images/' の後を取得
            
            # まず永続ディスク側でパスを検証・取得
            safe_path = os.path.normpath(os.path.join(BASE_FOLDER_NAME, relative_path))
            abs_base = os.path.abspath(BASE_FOLDER_NAME)
            abs_target = os.path.abspath(safe_path)
            
            if os.path.exists(safe_path) and os.path.isfile(safe_path) and abs_target.startswith(abs_base):
                target_file = safe_path
            else:
                # 無ければローカルのリポジトリ側を探す
                local_base = "注文リスト管理"
                safe_path_local = os.path.normpath(os.path.join(local_base, relative_path))
                abs_base_local = os.path.abspath(local_base)
                abs_target_local = os.path.abspath(safe_path_local)
                if os.path.exists(safe_path_local) and os.path.isfile(safe_path_local) and abs_target_local.startswith(abs_base_local):
                    target_file = safe_path_local
                else:
                    self.send_error(404, "Image not found")
                    return
                
            # Content-Typeの決定
            ext = os.path.splitext(target_file)[1].lower()
            mime_types = {
                '.png': 'image/png',
                '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg',
                '.gif': 'image/gif',
                '.webp': 'image/webp'
            }
            content_type = mime_types.get(ext, 'application/octet-stream')
            self.send_file(target_file, content_type)
            return
            
        # 商品リストデータ取得 API (DBから取得、管理画面からのinclude_hidden指定にも対応)
        elif path == '/api/orders':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            include_hidden = query_params.get("include_hidden", ["0"])[0] == "1"
            auth_token = query_params.get("token", [""])[0].strip()
            if include_hidden and auth_token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                where_clause = "" if include_hidden else "WHERE is_visible = 1"
                cursor.execute(f"""
                SELECT id, item_number, category, product_code, product_name,
                       body_color, design, retail_price, wholesale_price,
                       is_visible, deleted_images
                FROM products
                {where_clause}
                ORDER BY sort_order ASC, id ASC
                """)
                prod_rows = cursor.fetchall()
                conn.close()
            except Exception as e:
                self.send_json({"error": f"Failed to read products: {str(e)}"}, 500)
                return

            data_rows = []
            for pr in prod_rows:
                pid, item_no, cat_val, p_val, n_val, b_val, d_val, retail_val, wholesale_val, is_vis, del_raw = pr
                p_val = (p_val or "").strip()
                n_val = (n_val or "").strip()
                b_val = (b_val or "").strip()
                d_val = (d_val or "").strip()
                deleted_imgs = parse_deleted_images(del_raw)
                images, print_files = scan_product_assets(p_val, n_val, b_val, d_val, deleted_imgs)

                row_values = [
                    item_no or "",
                    cat_val or "",
                    p_val,
                    n_val,
                    b_val,
                    d_val,
                    format_price_str(retail_val),
                    format_price_str(wholesale_val),
                    "", "", "", "", "", "",
                    "", "", "", "", "", "",
                    "0"
                ]
                data_rows.append({
                    "original_index": pid,
                    "product_id": pid,
                    "is_editable": bool(p_val and n_val),
                    "is_visible": bool(is_vis),
                    "values": row_values,
                    "images": images,
                    "print_files": print_files
                })

            self.send_json({
                "headers": DISPLAY_HEADERS,
                "rows": data_rows
            })
            return
            
        elif path == '/api/admin/orders':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            auth_token = query_params.get("token", [""])[0]
            
            if auth_token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT id, order_number, company_name, contact_name, phone_number, total_quantity, total_amount, created_at
                FROM orders
                ORDER BY created_at DESC
                """)
                rows = cursor.fetchall()
                conn.close()
                
                orders = []
                for r in rows:
                    created_at_iso = r[7].replace(" ", "T") + "Z" if r[7] else ""
                    orders.append({
                        "id": r[0],
                        "order_number": r[1],
                        "company_name": r[2],
                        "contact_name": r[3],
                        "phone_number": r[4],
                        "total_quantity": r[5],
                        "total_amount": r[6],
                        "created_at": created_at_iso
                    })
                self.send_json({"orders": orders})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/order-details':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            auth_token = query_params.get("token", [""])[0]
            order_id = query_params.get("id", [""])[0]
            
            if auth_token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            if not order_id:
                self.send_json({"error": "Missing order ID"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                cursor.execute("SELECT id, order_number, company_name, contact_name, phone_number, total_quantity, total_amount, created_at FROM orders WHERE id = ?", (order_id,))
                order_row = cursor.fetchone()
                if not order_row:
                    conn.close()
                    self.send_json({"error": "Order not found"}, 404)
                    return
                    
                created_at_iso = order_row[7].replace(" ", "T") + "Z" if order_row[7] else ""
                order_summary = {
                    "id": order_row[0],
                    "order_number": order_row[1],
                    "company_name": order_row[2],
                    "contact_name": order_row[3],
                    "phone_number": order_row[4],
                    "total_quantity": order_row[5],
                    "total_amount": order_row[6],
                    "created_at": created_at_iso
                }
                
                cursor.execute("""
                SELECT product_code, product_name, body, design, wholesale_price,
                       qty_xs_std, qty_s_std, qty_m_std, qty_l_std, qty_xl_std, qty_xxl_std,
                       qty_xs_bd, qty_s_bd, qty_m_bd, qty_l_bd, qty_xl_bd, qty_xxl_bd,
                       subtotal_amount
                FROM order_items
                WHERE order_id = ?
                """, (order_id,))
                item_rows = cursor.fetchall()
                conn.close()
                
                items = []
                items = []
                for ir in item_rows:
                    product_code = ir[0].strip() if ir[0] else ""
                    product_name = ir[1].strip() if ir[1] else ""
                    body_val = ir[2].strip() if ir[2] else ""
                    design_val = ir[3].strip() if ir[3] else ""
                    
                    images = []
                    # 永続ディスクとローカルの両方から画像をスキャン
                    scanned_images = set()
                    valid_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
                    for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                        target_parent = find_product_folder(base_dir, product_code, product_name)
                        if target_parent:
                            cleaned_b = clean_folder_name(body_val)
                            cleaned_d = clean_folder_name(design_val)
                            subfolder_name = f"{cleaned_b}_{cleaned_d}"
                            folder_path = os.path.join(base_dir, target_parent, subfolder_name)
                            if os.path.exists(folder_path) and os.path.isdir(folder_path):
                                for item in sorted(os.listdir(folder_path), key=natural_sort_key):
                                    item_ext = os.path.splitext(item)[1].lower()
                                    if item_ext in valid_exts:
                                        scanned_images.add(f"/images/{target_parent}/{subfolder_name}/{item}")
                    images = sorted(list(scanned_images), key=natural_sort_key)
                    
                    items.append({
                        "product_code": product_code,
                        "product_name": product_name,
                        "body": body_val,
                        "design": design_val,
                        "wholesale_price": ir[4],
                        "qtys": list(ir[5:17]),
                        "subtotal_amount": ir[17],
                        "images": images
                    })
                    
                self.send_json({
                    "order": order_summary,
                    "items": items
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return
            
        elif path == '/api/client/orders':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            company = query_params.get("company", [""])[0].strip()
            name = query_params.get("name", [""])[0].strip()
            phone = query_params.get("phone", [""])[0].strip()
            
            if not company or not name or not phone:
                self.send_json({"error": "ご発注者様情報（貴社名、ご担当者名、お電話番号）を入力してください。"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                conn.create_function("clean_phone", 1, lambda p: "".join(c for c in p if c.isdigit()) if p else "")
                conn.create_function("clean_text", 1, lambda t: "".join(t.split()).lower() if t else "")
                cursor = conn.cursor()
                cursor.execute("""
                SELECT id, order_number, company_name, contact_name, phone_number, total_quantity, total_amount, created_at
                FROM orders
                WHERE clean_text(company_name) = clean_text(?)
                  AND clean_text(contact_name) = clean_text(?)
                  AND clean_phone(phone_number) = clean_phone(?)
                ORDER BY created_at DESC
                """, (company, name, phone))
                rows = cursor.fetchall()
                conn.close()
                
                orders = []
                for r in rows:
                    created_at_iso = r[7].replace(" ", "T") + "Z" if r[7] else ""
                    orders.append({
                        "id": r[0],
                        "order_number": r[1],
                        "company_name": r[2],
                        "contact_name": r[3],
                        "phone_number": r[4],
                        "total_quantity": r[5],
                        "total_amount": r[6],
                        "created_at": created_at_iso
                    })
                self.send_json({"orders": orders})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/client/order-details':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            order_id = query_params.get("id", [""])[0]
            company = query_params.get("company", [""])[0].strip()
            name = query_params.get("name", [""])[0].strip()
            phone = query_params.get("phone", [""])[0].strip()
            
            if not order_id or not company or not name or not phone:
                self.send_json({"error": "必須情報が不足しています。"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                conn.create_function("clean_phone", 1, lambda p: "".join(c for c in p if c.isdigit()) if p else "")
                conn.create_function("clean_text", 1, lambda t: "".join(t.split()).lower() if t else "")
                cursor = conn.cursor()
                
                # Verify identity matches the order
                cursor.execute("""
                SELECT id, order_number, company_name, contact_name, phone_number, total_quantity, total_amount, created_at 
                FROM orders 
                WHERE id = ? 
                  AND clean_text(company_name) = clean_text(?)
                  AND clean_text(contact_name) = clean_text(?)
                  AND clean_phone(phone_number) = clean_phone(?)
                """, (order_id, company, name, phone))
                order_row = cursor.fetchone()
                
                if not order_row:
                    conn.close()
                    self.send_json({"error": "一致するご発注履歴が見つかりませんでした。"}, 404)
                    return
                    
                created_at_iso = order_row[7].replace(" ", "T") + "Z" if order_row[7] else ""
                order_summary = {
                    "id": order_row[0],
                    "order_number": order_row[1],
                    "company_name": order_row[2],
                    "contact_name": order_row[3],
                    "phone_number": order_row[4],
                    "total_quantity": order_row[5],
                    "total_amount": order_row[6],
                    "created_at": created_at_iso
                }
                
                cursor.execute("""
                SELECT product_code, product_name, body, design, wholesale_price,
                       qty_xs_std, qty_s_std, qty_m_std, qty_l_std, qty_xl_std, qty_xxl_std,
                       qty_xs_bd, qty_s_bd, qty_m_bd, qty_l_bd, qty_xl_bd, qty_xxl_bd,
                       subtotal_amount
                FROM order_items
                WHERE order_id = ?
                """, (order_id,))
                item_rows = cursor.fetchall()
                conn.close()
                
                items = []
                for ir in item_rows:
                    items.append({
                        "product_code": ir[0].strip() if ir[0] else "",
                        "product_name": ir[1].strip() if ir[1] else "",
                        "body": ir[2].strip() if ir[2] else "",
                        "design": ir[3].strip() if ir[3] else "",
                        "wholesale_price": ir[4],
                        "qtys": list(ir[5:17]),
                        "subtotal_amount": ir[17]
                    })
                    
                self.send_json({
                    "order": order_summary,
                    "items": items
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return
            
        elif path == '/api/maker/orders':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT id, maker_name FROM makers WHERE password = ?", (token,))
                maker_row = cursor.fetchone()
                if not maker_row:
                    conn.close()
                    self.send_json({"error": "Unauthorized"}, 401)
                    return
                maker_id = maker_row[0]
                maker_name = maker_row[1]
                
                cursor.execute("""
                SELECT id, maker_order_number, source_order_number, total_quantity, status, created_at
                FROM maker_orders
                WHERE maker_id = ?
                ORDER BY created_at DESC
                """, (maker_id,))
                rows = cursor.fetchall()
                
                orders = []
                for r in rows:
                    order_id = r[0]
                    created_at_iso = r[5].replace(" ", "T") + "Z" if r[5] else ""
                    
                    # Fetch items for this order to find images and print files
                    cursor.execute("""
                    SELECT product_code, product_name, body, body_color, design
                    FROM maker_order_items
                    WHERE maker_order_id = ?
                    """, (order_id,))
                    item_rows = cursor.fetchall()
                    
                    thumbnail_url = None
                    print_files = []
                    
                    for ir in item_rows:
                        product_code = ir[0].strip() if ir[0] else ""
                        product_name = ir[1].strip() if ir[1] else ""
                        body_val = ir[2].strip() if ir[2] else ""
                        body_color = ir[3].strip() if ir[3] else ""
                        design_val = ir[4].strip() if ir[4] else ""
                        
                        original_body = body_color or get_original_body_color(product_code, body_val) or body_val
                        cleaned_b = clean_folder_name(original_body)
                        cleaned_d = clean_folder_name(design_val)
                        subfolder_name = f"{cleaned_b}_{cleaned_d}"
                        
                        valid_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
                        scanned_prints = set()
                        
                        for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                            target_parent = find_product_folder(base_dir, product_code, product_name)
                            if target_parent:
                                folder_path = os.path.join(base_dir, target_parent, subfolder_name)
                                
                                # Find thumbnail image (if not set yet)
                                if not thumbnail_url and os.path.exists(folder_path) and os.path.isdir(folder_path):
                                    found_images = sorted(
                                        [img for img in os.listdir(folder_path) if os.path.splitext(img)[1].lower() in valid_exts],
                                        key=natural_sort_key
                                    )
                                    if found_images:
                                        thumbnail_url = f"/images/{target_parent}/{subfolder_name}/{found_images[0]}"
                                
                                # Scan print files (Strict check under original body color folder)
                                print_folder = os.path.join(folder_path, "print")
                                if os.path.exists(print_folder) and os.path.isdir(print_folder):
                                    for f in os.listdir(print_folder):
                                        if os.path.isfile(os.path.join(print_folder, f)):
                                            scanned_prints.add(f)
                            
                        for filename in sorted(list(scanned_prints)):
                            download_url = f"/api/download-print?product_code={product_code}&body={urllib.parse.quote(original_body)}&design={urllib.parse.quote(design_val)}&filename={urllib.parse.quote(filename)}&token={token}"
                            print_files.append({
                                "product_code": product_code,
                                "filename": filename,
                                "download_url": download_url
                            })
                                
                    orders.append({
                        "id": order_id,
                        "maker_order_number": r[1],
                        "source_order_number": r[2] or "",
                        "total_quantity": r[3],
                        "status": r[4],
                        "created_at": created_at_iso,
                        "thumbnail_url": thumbnail_url,
                        "print_files": print_files
                    })
                conn.close()
                self.send_json({"orders": orders, "maker_name": maker_name})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/maker/order-details' or path == '/api/admin/maker-order-details':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            order_id = query_params.get("id", [""])[0]
            
            is_admin = (token == ADMIN_PASSWORD)
            maker_id = None
            
            if not is_admin:
                try:
                    conn = sqlite3.connect(DATABASE_FILE)
                    cursor = conn.cursor()
                    cursor.execute("SELECT id FROM makers WHERE password = ?", (token,))
                    row = cursor.fetchone()
                    if row:
                        maker_id = row[0]
                    conn.close()
                except Exception:
                    pass
                if maker_id is None:
                    self.send_json({"error": "Unauthorized"}, 401)
                    return
                    
            if not order_id:
                self.send_json({"error": "Missing order ID"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Fetch order details
                if is_admin:
                    cursor.execute("""
                    SELECT id, maker_order_number, source_order_number, total_quantity, status, created_at, maker_id
                    FROM maker_orders WHERE id = ?
                    """, (order_id,))
                else:
                    cursor.execute("""
                    SELECT id, maker_order_number, source_order_number, total_quantity, status, created_at, maker_id
                    FROM maker_orders WHERE id = ? AND maker_id = ?
                    """, (order_id, maker_id))
                    
                order_row = cursor.fetchone()
                if not order_row:
                    conn.close()
                    self.send_json({"error": "Order not found"}, 404)
                    return
                    
                created_at_iso = order_row[5].replace(" ", "T") + "Z" if order_row[5] else ""
                
                # Let's get maker_name for details
                cursor.execute("SELECT maker_name FROM makers WHERE id = ?", (order_row[6],))
                assigned_maker_row = cursor.fetchone()
                assigned_maker_name = assigned_maker_row[0] if assigned_maker_row else "未設定"
                
                order_summary = {
                    "id": order_row[0],
                    "maker_order_number": order_row[1],
                    "source_order_number": order_row[2] or "",
                    "total_quantity": order_row[3],
                    "status": order_row[4],
                    "created_at": created_at_iso,
                    "maker_id": order_row[6],
                    "maker_name": assigned_maker_name
                }
                
                cursor.execute("""
                SELECT product_code, product_name, body, body_color, design,
                       qty_xs_std, qty_s_std, qty_m_std, qty_l_std, qty_xl_std, qty_xxl_std,
                       qty_xs_bd, qty_s_bd, qty_m_bd, qty_l_bd, qty_xl_bd, qty_xxl_bd
                FROM maker_order_items
                WHERE maker_order_id = ?
                """, (order_id,))
                item_rows = cursor.fetchall()
                conn.close()
                
                items = []
                for ir in item_rows:
                    product_code = ir[0].strip() if ir[0] else ""
                    product_name = ir[1].strip() if ir[1] else ""
                    body_val = ir[2].strip() if ir[2] else ""
                    body_color = ir[3].strip() if ir[3] else ""
                    design_val = ir[4].strip() if ir[4] else ""
                    
                    # Fill missing product name from DB/CSV if empty
                    if not product_name:
                        product_name = get_product_name_from_master(product_code)
                        if not product_name and os.path.exists(CSV_FILENAME):
                            try:
                                with open(CSV_FILENAME, mode='r', encoding='cp932') as f:
                                    reader = csv.reader(f)
                                    csv_rows = list(reader)
                                    if len(csv_rows) > 6:
                                        header = csv_rows[5]
                                        p_idx = header.index("品番")
                                        n_idx = header.index("商品名")
                                        for r in csv_rows[6:]:
                                            if len(r) > max(p_idx, n_idx) and r[p_idx].strip() == product_code:
                                                product_name = r[n_idx].strip()
                                                break
                            except Exception as e:
                                print(f"CSV read warning: {e}")
                        if not product_name:
                            product_name = "（商品名不明）"
                    
                    original_body = body_color or get_original_body_color(product_code, body_val) or body_val
                    images, print_files = scan_product_assets(product_code, product_name, original_body, design_val)
                    
                    items.append({
                        "product_code": product_code,
                        "product_name": product_name,
                        "body": body_val,
                        "body_color": body_color,
                        "design": design_val,
                        "qtys": list(ir[5:17]),
                        "print_files": print_files,
                        "images": images
                    })
                    
                self.send_json({
                    "order": order_summary,
                    "items": items
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/maker-orders':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT mo.id, mo.maker_order_number, mo.source_order_number, mo.total_quantity, mo.status, mo.created_at, mo.maker_id, m.maker_name
                FROM maker_orders mo
                LEFT JOIN makers m ON mo.maker_id = m.id
                ORDER BY mo.created_at DESC
                """)
                rows = cursor.fetchall()
                
                orders = []
                for r in rows:
                    order_id = r[0]
                    created_at_iso = r[5].replace(" ", "T") + "Z" if r[5] else ""
                    
                    # Fetch items for this order to find images and print files
                    cursor.execute("""
                    SELECT product_code, product_name, body, body_color, design
                    FROM maker_order_items
                    WHERE maker_order_id = ?
                    """, (order_id,))
                    item_rows = cursor.fetchall()
                    
                    thumbnail_url = None
                    print_files = []
                    
                    for ir in item_rows:
                        product_code = ir[0].strip() if ir[0] else ""
                        product_name = ir[1].strip() if ir[1] else ""
                        body_val = ir[2].strip() if ir[2] else ""
                        body_color = ir[3].strip() if ir[3] else ""
                        design_val = ir[4].strip() if ir[4] else ""
                        
                        original_body = body_color or get_original_body_color(product_code, body_val) or body_val
                        cleaned_b = clean_folder_name(original_body)
                        cleaned_d = clean_folder_name(design_val)
                        subfolder_name = f"{cleaned_b}_{cleaned_d}"
                        
                        valid_exts = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
                        scanned_prints = set()
                        
                        for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                            target_parent = find_product_folder(base_dir, product_code, product_name)
                            if target_parent:
                                folder_path = os.path.join(base_dir, target_parent, subfolder_name)
                                if not thumbnail_url and os.path.exists(folder_path) and os.path.isdir(folder_path):
                                    found_images = sorted(
                                        [img for img in os.listdir(folder_path) if os.path.splitext(img)[1].lower() in valid_exts],
                                        key=natural_sort_key
                                    )
                                    if found_images:
                                        thumbnail_url = f"/images/{target_parent}/{subfolder_name}/{found_images[0]}"
                                        
                                print_folder = os.path.join(folder_path, "print")
                                if os.path.exists(print_folder) and os.path.isdir(print_folder):
                                    for f in os.listdir(print_folder):
                                        if os.path.isfile(os.path.join(print_folder, f)):
                                            scanned_prints.add(f)
                                            
                        for filename in sorted(list(scanned_prints)):
                            download_url = f"/api/download-print?product_code={product_code}&body={urllib.parse.quote(original_body)}&design={urllib.parse.quote(design_val)}&filename={urllib.parse.quote(filename)}&token=rollin-maker"
                            print_files.append({
                                "product_code": product_code,
                                "filename": filename,
                                "download_url": download_url
                            })
                                
                    orders.append({
                        "id": order_id,
                        "maker_order_number": r[1],
                        "source_order_number": r[2] or "",
                        "total_quantity": r[3],
                        "status": r[4],
                        "created_at": created_at_iso,
                        "thumbnail_url": thumbnail_url,
                        "print_files": print_files,
                        "maker_id": r[6],
                        "maker_name": r[7] or "未設定"
                    })
                conn.close()
                self.send_json({"orders": orders})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/maker-bodies':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT DISTINCT body FROM maker_order_items WHERE body IS NOT NULL AND body != ''")
                rows = cursor.fetchall()
                conn.close()
                
                db_bodies = [r[0] for r in rows]
                self.send_json({"bodies": db_bodies})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/system-status':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            db_dir = os.path.dirname(DATABASE_FILE) or "."
            is_db_dir_writable = os.access(db_dir, os.W_OK)
            is_persistent = "/data" in DATABASE_FILE
            
            self.send_json({
                "database_path": DATABASE_FILE,
                "is_persistent": is_persistent and not IS_DATABASE_FALLBACK,
                "is_writable": is_db_dir_writable,
                "base_folder_path": BASE_FOLDER_NAME,
                "is_fallback": IS_DATABASE_FALLBACK,
                "error_message": DATABASE_ERROR_MESSAGE
            })
            return

        elif path == '/api/admin/makers':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT id, maker_code, maker_name, password, created_at FROM makers ORDER BY created_at DESC")
                rows = cursor.fetchall()
                conn.close()
                
                makers = []
                for r in rows:
                    makers.append({
                        "id": r[0],
                        "maker_code": r[1],
                        "maker_name": r[2],
                        "password": r[3],
                        "created_at": r[4]
                    })
                self.send_json({"makers": makers})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT id, item_number, category, product_code, product_name,
                       body_color, design, retail_price, wholesale_price,
                       sort_order, is_visible, deleted_images, created_at, updated_at
                FROM products
                ORDER BY sort_order ASC, id ASC
                """)
                rows = cursor.fetchall()
                conn.close()

                products = []
                categories = []
                max_num = 0
                for r in rows:
                    pid, item_no, cat_val, p_code, p_name, b_color, d_val, retail, wholesale, sort_ord, is_vis, del_raw, c_at, u_at = r
                    if cat_val and cat_val not in categories:
                        categories.append(cat_val)
                    if item_no and item_no.isdigit():
                        max_num = max(max_num, int(item_no))
                    deleted_imgs = parse_deleted_images(del_raw)
                    images, print_files = scan_product_assets(p_code, p_name, b_color, d_val, deleted_imgs)
                    image_items = [
                        {"url": url, "filename": os.path.basename(urllib.parse.urlparse(url).path)}
                        for url in images
                    ]
                    products.append({
                        "id": pid,
                        "item_number": item_no,
                        "category": cat_val,
                        "product_code": p_code,
                        "product_name": p_name,
                        "body_color": b_color,
                        "design": d_val,
                        "retail_price": retail,
                        "wholesale_price": wholesale,
                        "sort_order": sort_ord,
                        "is_visible": bool(is_vis),
                        "images": images,
                        "image_items": image_items,
                        "print_files": print_files,
                        "created_at": c_at,
                        "updated_at": u_at
                    })
                self.send_json({
                    "products": products,
                    "categories": categories,
                    "next_item_number": str(max_num + 1)
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/export-csv':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            token = query_params.get("token", [""])[0].strip()
            include_hidden = query_params.get("include_hidden", ["0"])[0] == "1"
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            try:
                header_rows = []
                if os.path.exists(CSV_FILENAME):
                    with open(CSV_FILENAME, mode='r', encoding='cp932') as f:
                        existing = list(csv.reader(f))
                    if len(existing) >= 8:
                        header_rows = existing[:8]
                if not header_rows:
                    header_rows = [
                        ["ご注文リスト"] + [""] * 21,
                        [""] * 22,
                        [""] * 22,
                        [""] * 22,
                        [""] * 22,
                        ['＃', 'ボディ\nタイプ', '品番', '商品名', 'カラーパターン', '', '販売価格', '卸価格', '', '数量', '', '', '', '', '', '', '', '', '', '', '金額計', ''],
                        ['', '', '', '', 'ボディ', 'デザイン'] + [''] * 16,
                        [''] * 8 + ['XS', 'S', 'M', 'L', 'XL', 'XXL', 'XS', 'S', 'M', 'L', 'XL', 'XXL', '', '']
                    ]

                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                where_clause = "" if include_hidden else "WHERE is_visible = 1"
                cursor.execute(f"""
                SELECT item_number, category, product_code, product_name,
                       body_color, design, retail_price, wholesale_price
                FROM products
                {where_clause}
                ORDER BY sort_order ASC, id ASC
                """)
                prod_rows = cursor.fetchall()
                conn.close()

                buf = io.StringIO()
                writer = csv.writer(buf, lineterminator='\r\n')
                writer.writerows(header_rows)
                for r in prod_rows:
                    row_out = [
                        r[0] or "",
                        r[1] or "",
                        r[2] or "",
                        r[3] or "",
                        r[4] or "",
                        r[5] or "",
                        format_price_str(r[6]),
                        format_price_str(r[7]),
                        "", "", "", "", "", "",
                        "", "", "", "", "", "",
                        "0", ""
                    ]
                    writer.writerow(row_out)

                csv_bytes = buf.getvalue().encode('cp932', errors='replace')
                filename = f"注文リスト_{datetime.now().strftime('%Y%m%d')}.csv"
                quoted_filename = urllib.parse.quote(filename)
                self.send_response(200)
                self.send_header('Content-Type', 'text/csv; charset=shift_jis')
                self.send_header('Content-Disposition', f"attachment; filename*=UTF-8''{quoted_filename}")
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(csv_bytes)
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/download-print':
            query_params = urllib.parse.parse_qs(parsed_url.query)
            product_code = query_params.get("product_code", [""])[0].strip()
            product_name_param = query_params.get("product_name", [""])[0].strip()
            body = query_params.get("body", [""])[0].strip()
            design = query_params.get("design", [""])[0].strip()
            filename_param = query_params.get("filename", [""])[0].strip()
            token = query_params.get("token", [""])[0].strip()
            
            is_valid_token = (token == ADMIN_PASSWORD)
            
            if not is_valid_token:
                try:
                    conn = sqlite3.connect(DATABASE_FILE)
                    cursor = conn.cursor()
                    cursor.execute("SELECT id FROM makers WHERE password = ?", (token,))
                    if cursor.fetchone():
                        is_valid_token = True
                    conn.close()
                except Exception:
                    pass
                    
            if not is_valid_token:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            if not product_code:
                self.send_json({"error": "Missing product code"}, 400)
                return
                
            # Retrieve product_name from database for exact folder matching
            product_name = product_name_param
            if not product_name:
                try:
                    conn = sqlite3.connect(DATABASE_FILE)
                    cursor = conn.cursor()
                    cursor.execute("SELECT product_name FROM maker_order_items WHERE product_code = ? LIMIT 1", (product_code,))
                    row = cursor.fetchone()
                    if row:
                        product_name = row[0]
                    else:
                        cursor.execute("SELECT product_name FROM order_items WHERE product_code = ? LIMIT 1", (product_code,))
                        row = cursor.fetchone()
                        if row:
                            product_name = row[0]
                    conn.close()
                except Exception:
                    pass

            target_parent = None
            used_base_dir = None
            for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                target_parent = find_product_folder(base_dir, product_code, product_name)
                if target_parent:
                    used_base_dir = base_dir
                    break
            
            if not target_parent:
                self.send_json({"error": "Product folder not found"}, 404)
                return
                
            original_body = get_original_body_color(product_code, body) or body
            cleaned_b = clean_folder_name(original_body)
            cleaned_d = clean_folder_name(design)
            subfolder_name = f"{cleaned_b}_{cleaned_d}"
            print_folder = os.path.join(used_base_dir, target_parent, subfolder_name, "print")
            
            file_path = None
            file_name = None
            
            # Try to find the file in the exact matching directory
            if os.path.exists(print_folder) and os.path.isdir(print_folder):
                files = os.listdir(print_folder)
                if filename_param and filename_param in files:
                    file_name = filename_param
                    file_path = os.path.join(print_folder, filename_param)
                elif not filename_param and files:
                    file_name = files[0]
                    file_path = os.path.join(print_folder, file_name)
                                    
            if not file_path or not os.path.exists(file_path):
                self.send_json({"error": "Print file not found"}, 404)
                return
                
            self.send_response(200)
            quoted_filename = urllib.parse.quote(file_name)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', f"attachment; filename*=UTF-8''{quoted_filename}")
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            with open(file_path, 'rb') as f:
                self.wfile.write(f.read())
            return
            
        else:
            self.send_error(404, "Not Found")

    def do_POST(self):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        
        # CSVデータ更新 API
        if path == '/api/orders':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                updated_rows = req_data.get("rows", [])
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            # CSVの書き換え
            if not os.path.exists(CSV_FILENAME):
                self.send_json({"error": "CSV file not found"}, 404)
                return
                
            try:
                # 一旦元のCSVをすべて読み込む
                with open(CSV_FILENAME, mode='r', encoding='cp932') as f:
                    reader = csv.reader(f)
                    all_rows = list(reader)
            except Exception as e:
                self.send_json({"error": f"Failed to read CSV: {str(e)}"}, 500)
                return
                
            # 送られてきたデータで行を更新
            # 各 updated_row は { original_index: N, values: [...] } の形式
            for u_row in updated_rows:
                idx = u_row.get("original_index")
                vals = u_row.get("values")
                if idx is not None and vals is not None and 6 <= idx < len(all_rows):
                    # 列数を元のヘッダー数に合わせる
                    header_len = len(all_rows[5])
                    if len(vals) > header_len:
                        vals = vals[:header_len]
                    elif len(vals) < header_len:
                        vals = vals + [""] * (header_len - len(vals))
                    all_rows[idx] = vals
                    
            # CSVに書き戻す
            try:
                with open(CSV_FILENAME, mode='w', encoding='cp932', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerows(all_rows)
            except Exception as e:
                self.send_json({"error": f"Failed to save CSV: {str(e)}"}, 500)
                return
                
            self.send_json({"status": "success", "message": "CSV updated successfully"})
            return
            
        elif path == '/api/submit-order':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                client_info = req_data.get("clientInfo", {})
                items = req_data.get("items", [])
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            company_name = client_info.get("company", "").strip()
            contact_name = client_info.get("name", "").strip()
            phone_number = client_info.get("phone", "").strip()
            
            if not company_name or not contact_name or not phone_number:
                self.send_json({"error": "ご発注者様情報（貴社名、ご担当者名、お電話番号）を入力してください。"}, 400)
                return
                
            if not items:
                self.send_json({"error": "ご発注数量が入力されている商品がありません。"}, 400)
                return
                
            try:
                import datetime
                
                today_str = datetime.datetime.now().strftime("%Y%m%d")
                
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Sequential order numbering
                cursor.execute("SELECT count(*) FROM orders WHERE order_number LIKE ?", (f"R3-{today_str}-%",))
                count = cursor.fetchone()[0]
                seq = count + 1
                order_number = f"R3-{today_str}-{seq:03d}"
                
                total_qty = 0
                total_amount = 0.0
                
                db_items = []
                for item in items:
                    vals = item.get("values", [])
                    code = vals[2].strip() if len(vals) > 2 and vals[2] else ""
                    name = vals[3].strip() if len(vals) > 3 and vals[3] else ""
                    body = vals[4].strip() if len(vals) > 4 and vals[4] else ""
                    design = vals[5].strip() if len(vals) > 5 and vals[5] else ""
                    price = float(vals[7]) if len(vals) > 7 and vals[7] else 0.0
                    subtotal = float(vals[20]) if len(vals) > 20 and vals[20] else 0.0
                    
                    qtys = []
                    for idx in range(8, 20):
                        qty = int(vals[idx]) if idx < len(vals) and vals[idx] else 0
                        qtys.append(qty)
                        total_qty += qty
                        
                    total_amount += subtotal
                    
                    db_items.append((
                        code, name, body, design, price,
                        qtys[0], qtys[1], qtys[2], qtys[3], qtys[4], qtys[5],
                        qtys[6], qtys[7], qtys[8], qtys[9], qtys[10], qtys[11],
                        subtotal
                    ))
                    
                # Save Order Summary
                cursor.execute("""
                INSERT INTO orders (order_number, company_name, contact_name, phone_number, total_quantity, total_amount)
                VALUES (?, ?, ?, ?, ?, ?)
                """, (order_number, company_name, contact_name, phone_number, total_qty, total_amount))
                
                order_id = cursor.lastrowid
                
                # Save Items
                for db_item in db_items:
                    cursor.execute("""
                    INSERT INTO order_items (
                        order_id, product_code, product_name, body, design, wholesale_price,
                        qty_xs_std, qty_s_std, qty_m_std, qty_l_std, qty_xl_std, qty_xxl_std,
                        qty_xs_bd, qty_s_bd, qty_m_bd, qty_l_bd, qty_xl_bd, qty_xxl_bd,
                        subtotal_amount
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (order_id,) + db_item)
                    
                conn.commit()
                conn.close()
                
                self.send_json({"status": "success", "order_number": order_number})
                
            except Exception as e:
                if 'conn' in locals():
                    conn.rollback()
                    conn.close()
                self.send_json({"error": f"Database error: {str(e)}"}, 500)
                return
                
        elif path == '/api/maker/login':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                password = req_data.get("password", "").strip()
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT id, maker_name FROM makers WHERE password = ?", (password,))
                row = cursor.fetchone()
                conn.close()
                
                if row:
                    self.send_json({"status": "success", "token": password, "maker_name": row[1]})
                else:
                    self.send_json({"error": "パスワードが正しくありません。"}, 401)
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/maker-orders/create':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                maker_id = req_data.get("maker_id")
                source_order_number = req_data.get("source_order_number", None)
                items = req_data.get("items", [])
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            if not items:
                self.send_json({"error": "発注数量が入力されている商品がありません。"}, 400)
                return
                
            try:
                import datetime
                today_str = datetime.datetime.now().strftime("%Y%m%d")
                
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Generate Maker Order Number
                cursor.execute("SELECT count(*) FROM maker_orders WHERE maker_order_number LIKE ?", (f"MK-{today_str}-%",))
                count = cursor.fetchone()[0]
                seq = count + 1
                maker_order_number = f"MK-{today_str}-{seq:03d}"
                
                total_qty = 0
                db_items = []
                for item in items:
                    code = item.get("product_code", "").strip()
                    name = item.get("product_name", "").strip()
                    body = item.get("body", "").strip()
                    body_color = item.get("body_color", "").strip()
                    design = item.get("design", "").strip()
                    qtys = item.get("qtys", [0]*12)
                    
                    item_qty = sum(qtys)
                    total_qty += item_qty
                    
                    db_items.append((
                        code, name, body, body_color, design,
                        qtys[0], qtys[1], qtys[2], qtys[3], qtys[4], qtys[5],
                        qtys[6], qtys[7], qtys[8], qtys[9], qtys[10], qtys[11]
                    ))
                
                # Insert Maker Order
                cursor.execute("""
                INSERT INTO maker_orders (maker_order_number, source_order_number, total_quantity, status, maker_id)
                VALUES (?, ?, ?, '発注済', ?)
                """, (maker_order_number, source_order_number, total_qty, maker_id))
                
                maker_order_id = cursor.lastrowid
                
                # Insert Items
                for db_item in db_items:
                    cursor.execute("""
                    INSERT INTO maker_order_items (
                        maker_order_id, product_code, product_name, body, body_color, design,
                        qty_xs_std, qty_s_std, qty_m_std, qty_l_std, qty_xl_std, qty_xxl_std,
                        qty_xs_bd, qty_s_bd, qty_m_bd, qty_l_bd, qty_xl_bd, qty_xxl_bd
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (maker_order_id,) + db_item)
                    
                conn.commit()
                conn.close()
                
                self.send_json({"status": "success", "maker_order_number": maker_order_number})
                
            except Exception as e:
                if 'conn' in locals():
                    conn.rollback()
                    conn.close()
                self.send_json({"error": f"Database error: {str(e)}"}, 500)
                return
            return

        elif path == '/api/admin/maker-orders/update-status':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                order_id = req_data.get("id")
                status = req_data.get("status")
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("UPDATE maker_orders SET status = ? WHERE id = ?", (status, order_id))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/maker/orders/update-status':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                order_id = req_data.get("id")
                status = req_data.get("status")
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Identify maker by password token
                cursor.execute("SELECT id FROM makers WHERE password = ?", (token,))
                maker_row = cursor.fetchone()
                if not maker_row:
                    conn.close()
                    self.send_json({"error": "Unauthorized"}, 401)
                    return
                maker_id = maker_row[0]
                
                # Check status and maker ownership
                cursor.execute("SELECT status, maker_id FROM maker_orders WHERE id = ?", (order_id,))
                current_status_row = cursor.fetchone()
                if not current_status_row:
                    conn.close()
                    self.send_json({"error": "発注データが見つかりません。"}, 404)
                    return
                if current_status_row[1] != maker_id:
                    conn.close()
                    self.send_json({"error": "Unauthorized"}, 401)
                    return
                if current_status_row[0] == "受取済" or current_status_row[0] == "納品完了":
                    conn.close()
                    self.send_json({"error": "受取済の発注データは変更できません。"}, 400)
                    return
                    
                if status not in ["発注済", "製作済"]:
                    conn.close()
                    self.send_json({"error": "製作業者はこのステータスに変更できません。"}, 400)
                    return
                    
                cursor.execute("UPDATE maker_orders SET status = ? WHERE id = ?", (status, order_id))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/orders/delete':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                order_id = req_data.get("id")
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM order_items WHERE order_id = ?", (order_id,))
                cursor.execute("DELETE FROM orders WHERE id = ?", (order_id,))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/maker-orders/delete':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                order_id = req_data.get("id")
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM maker_order_items WHERE maker_order_id = ?", (order_id,))
                cursor.execute("DELETE FROM maker_orders WHERE id = ?", (order_id,))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/makers/create':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                maker_code = req_data.get("maker_code", "").strip()
                maker_name = req_data.get("maker_name", "").strip()
                password = req_data.get("password", "").strip()
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            if not maker_code or not maker_name or not password:
                self.send_json({"error": "メーカー名、メーカーコード、パスワードをすべて入力してください。"}, 400)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Check password uniqueness across admin and makers
                if password == ADMIN_PASSWORD:
                    conn.close()
                    self.send_json({"error": "このパスワードは管理者と重複するため使用できません。"}, 400)
                    return
                    
                # Check unique code or password
                cursor.execute("SELECT count(*) FROM makers WHERE maker_code = ? OR password = ?", (maker_code, password))
                if cursor.fetchone()[0] > 0:
                    conn.close()
                    self.send_json({"error": "メーカーコードまたはパスワードが既に使われています。別の値を入力してください。"}, 400)
                    return
                    
                cursor.execute("""
                INSERT INTO makers (maker_code, maker_name, password)
                VALUES (?, ?, ?)
                """, (maker_code, maker_name, password))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/makers/delete':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                maker_id = req_data.get("id")
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                
                # Find default maker
                cursor.execute("SELECT id FROM makers WHERE maker_code = 'DEFAULT'")
                default_maker_id_row = cursor.fetchone()
                default_maker_id = default_maker_id_row[0] if default_maker_id_row else None
                
                if int(maker_id) == default_maker_id:
                    conn.close()
                    self.send_json({"error": "デフォルトの製作業者は削除できません。"}, 400)
                    return
                    
                # Delete maker
                cursor.execute("DELETE FROM makers WHERE id = ?", (maker_id,))
                
                # Re-assign deleted maker's orders to default maker
                if default_maker_id is not None:
                    cursor.execute("UPDATE maker_orders SET maker_id = ? WHERE maker_id = ?", (default_maker_id, maker_id))
                    
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/upload-print':
            form_fields, err_msg = parse_multipart_form(self)
            if err_msg:
                self.send_json({"error": err_msg}, 400)
                return

            token = form_fields.get("token", "")
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            product_code = form_fields.get("product_code", "").strip()
            product_name = form_fields.get("product_name", "").strip()
            body = form_fields.get("body", "").strip()
            design = form_fields.get("design", "").strip()
            file_data = form_fields.get("file")
            
            if not product_code or not product_name or not body or not design or not isinstance(file_data, dict):
                self.send_json({"error": "Missing required fields or file"}, 400)
                return
                
            try:
                _, _, target_sub = resolve_persistent_product_subfolder(product_code, product_name, body, design)
                print_folder = os.path.join(target_sub, "print")
                os.makedirs(print_folder, exist_ok=True)
                
                filename = os.path.basename(file_data["filename"])
                target_file_path = os.path.join(print_folder, filename)
                
                with open(target_file_path, "wb") as f:
                    f.write(file_data["content"])
                    
                self.send_json({"status": "success", "filename": filename})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/create':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_data = json.loads(post_data.decode('utf-8'))
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return

            if req_data.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            category = str(req_data.get("category", "")).strip()
            product_code = str(req_data.get("product_code", "")).strip()
            product_name = str(req_data.get("product_name", "")).strip()
            body_color = str(req_data.get("body_color", "")).strip()
            design = str(req_data.get("design", "1パターン")).strip() or "1パターン"
            item_number = str(req_data.get("item_number", "")).strip()
            is_visible = 1 if req_data.get("is_visible", True) else 0

            if not category or not product_code or not product_name or not body_color:
                self.send_json({"error": "カテゴリ・品番・商品名・ボディカラーは必須です"}, 400)
                return

            try:
                retail_price = float(req_data.get("retail_price", 0) or 0)
                wholesale_price = float(req_data.get("wholesale_price", 0) or 0)
            except ValueError:
                self.send_json({"error": "価格は数値で入力してください"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                if not item_number:
                    cursor.execute("SELECT item_number FROM products")
                    max_num = 0
                    for (ino,) in cursor.fetchall():
                        if ino and ino.strip().isdigit():
                            max_num = max(max_num, int(ino.strip()))
                    item_number = str(max_num + 1)

                cursor.execute("SELECT COALESCE(MAX(sort_order), 0) FROM products")
                next_sort = (cursor.fetchone()[0] or 0) + 1

                cursor.execute("""
                INSERT INTO products (
                    item_number, category, product_code, product_name,
                    body_color, design, retail_price, wholesale_price,
                    sort_order, is_visible, deleted_images
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]')
                """, (item_number, category, product_code, product_name,
                      body_color, design, retail_price, wholesale_price,
                      next_sort, is_visible))
                new_id = cursor.lastrowid
                conn.commit()
                conn.close()
                self.send_json({"status": "success", "id": new_id, "item_number": item_number})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/update':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_data = json.loads(post_data.decode('utf-8'))
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return

            if req_data.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            product_id = req_data.get("id")
            category = str(req_data.get("category", "")).strip()
            product_code = str(req_data.get("product_code", "")).strip()
            product_name = str(req_data.get("product_name", "")).strip()
            body_color = str(req_data.get("body_color", "")).strip()
            design = str(req_data.get("design", "1パターン")).strip() or "1パターン"
            item_number = str(req_data.get("item_number", "")).strip()
            is_visible = 1 if req_data.get("is_visible", True) else 0

            if not product_id or not category or not product_code or not product_name or not body_color:
                self.send_json({"error": "ID・カテゴリ・品番・商品名・ボディカラーは必須です"}, 400)
                return

            try:
                retail_price = float(req_data.get("retail_price", 0) or 0)
                wholesale_price = float(req_data.get("wholesale_price", 0) or 0)
            except ValueError:
                self.send_json({"error": "価格は数値で入力してください"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT product_code, product_name, body_color, design, item_number
                FROM products WHERE id = ?
                """, (product_id,))
                existing = cursor.fetchone()
                if not existing:
                    conn.close()
                    self.send_json({"error": "Product not found"}, 404)
                    return

                old_code, old_name, old_body, old_design, old_item_no = existing
                migrate_product_assets_dir(
                    old_code, old_name, old_body, old_design,
                    product_code, product_name, body_color, design
                )

                cursor.execute("""
                UPDATE products
                SET item_number = ?, category = ?, product_code = ?, product_name = ?,
                    body_color = ?, design = ?, retail_price = ?, wholesale_price = ?,
                    is_visible = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (item_number or old_item_no, category, product_code, product_name,
                      body_color, design, retail_price, wholesale_price,
                      is_visible, product_id))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/toggle-visibility':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_data = json.loads(post_data.decode('utf-8'))
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return

            if req_data.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            product_id = req_data.get("id")
            if not product_id:
                self.send_json({"error": "Missing product id"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("SELECT is_visible FROM products WHERE id = ?", (product_id,))
                row = cursor.fetchone()
                if not row:
                    conn.close()
                    self.send_json({"error": "Product not found"}, 404)
                    return
                new_val = 0 if row[0] else 1
                cursor.execute("UPDATE products SET is_visible = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (new_val, product_id))
                conn.commit()
                conn.close()
                self.send_json({"status": "success", "is_visible": bool(new_val)})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/delete':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_data = json.loads(post_data.decode('utf-8'))
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return

            if req_data.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            product_id = req_data.get("id")
            if not product_id:
                self.send_json({"error": "Missing product id"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("DELETE FROM products WHERE id = ?", (product_id,))
                conn.commit()
                conn.close()
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/upload-image':
            form_fields, err_msg = parse_multipart_form(self)
            if err_msg:
                self.send_json({"error": err_msg}, 400)
                return

            if form_fields.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            product_id = form_fields.get("product_id", "").strip()
            slot = form_fields.get("slot", "extra").strip().lower()
            file_data = form_fields.get("file")

            if not product_id or not isinstance(file_data, dict):
                self.send_json({"error": "Missing product_id or file"}, 400)
                return

            orig_filename = os.path.basename(file_data["filename"])
            ext = os.path.splitext(orig_filename)[1].lower()
            if ext not in VALID_IMAGE_EXTS:
                self.send_json({"error": "対応していない画像形式です (PNG/JPG/GIF/WEBPのみ)"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT product_code, product_name, body_color, design, deleted_images
                FROM products WHERE id = ?
                """, (product_id,))
                row = cursor.fetchone()
                if not row:
                    conn.close()
                    self.send_json({"error": "Product not found"}, 404)
                    return

                p_code, p_name, b_color, d_val, del_raw = row
                deleted_imgs = parse_deleted_images(del_raw)

                _, _, target_sub = resolve_persistent_product_subfolder(p_code, p_name, b_color, d_val)
                os.makedirs(target_sub, exist_ok=True)

                if slot == "front":
                    target_name = f"01_正面{ext}"
                    for prev_ext in VALID_IMAGE_EXTS:
                        prev_path = os.path.join(target_sub, f"01_正面{prev_ext}")
                        if os.path.exists(prev_path):
                            os.remove(prev_path)
                elif slot == "back":
                    target_name = f"02_背面{ext}"
                    for prev_ext in VALID_IMAGE_EXTS:
                        prev_path = os.path.join(target_sub, f"02_背面{prev_ext}")
                        if os.path.exists(prev_path):
                            os.remove(prev_path)
                else:
                    clean_base = clean_folder_name(os.path.splitext(orig_filename)[0]) or "image"
                    target_name = f"03_{clean_base}{ext}" if not clean_base.startswith("03_") else f"{clean_base}{ext}"

                target_path = os.path.join(target_sub, target_name)
                with open(target_path, "wb") as f:
                    f.write(file_data["content"])

                if target_name in deleted_imgs:
                    deleted_imgs = [x for x in deleted_imgs if x != target_name]
                    cursor.execute("UPDATE products SET deleted_images = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                   (json.dumps(deleted_imgs, ensure_ascii=False), product_id))
                    conn.commit()
                conn.close()

                images, _ = scan_product_assets(p_code, p_name, b_color, d_val, deleted_imgs)
                self.send_json({"status": "success", "filename": target_name, "images": images})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/products/delete-image':
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            try:
                req_data = json.loads(post_data.decode('utf-8'))
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return

            if req_data.get("token", "") != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return

            product_id = req_data.get("product_id")
            filename = os.path.basename(str(req_data.get("filename", "")).strip())
            if not product_id or not filename:
                self.send_json({"error": "Missing product_id or filename"}, 400)
                return

            try:
                conn = sqlite3.connect(DATABASE_FILE)
                cursor = conn.cursor()
                cursor.execute("""
                SELECT product_code, product_name, body_color, design, deleted_images
                FROM products WHERE id = ?
                """, (product_id,))
                row = cursor.fetchone()
                if not row:
                    conn.close()
                    self.send_json({"error": "Product not found"}, 404)
                    return

                p_code, p_name, b_color, d_val, del_raw = row
                deleted_imgs = parse_deleted_images(del_raw)

                cleaned_b = clean_folder_name(b_color)
                cleaned_d = clean_folder_name(d_val)
                subfolder_name = f"{cleaned_b}_{cleaned_d}"
                for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                    target_parent = find_product_folder(base_dir, p_code, p_name)
                    if not target_parent:
                        continue
                    file_path = os.path.join(base_dir, target_parent, subfolder_name, filename)
                    if os.path.exists(file_path) and os.path.isfile(file_path):
                        os.remove(file_path)

                if filename not in deleted_imgs:
                    deleted_imgs.append(filename)
                    cursor.execute("UPDATE products SET deleted_images = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                                   (json.dumps(deleted_imgs, ensure_ascii=False), product_id))
                    conn.commit()
                conn.close()

                images, _ = scan_product_assets(p_code, p_name, b_color, d_val, deleted_imgs)
                self.send_json({"status": "success", "images": images})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == '/api/admin/delete-print':
            content_length = int(self.headers['Content-Length'])
            post_data = self.rfile.read(content_length)
            
            try:
                req_data = json.loads(post_data.decode('utf-8'))
                token = req_data.get("token", "")
                product_code = req_data.get("product_code", "").strip()
                product_name = req_data.get("product_name", "").strip()
                body = req_data.get("body", "").strip()
                design = req_data.get("design", "").strip()
                filename = req_data.get("filename", "").strip()
            except Exception as e:
                self.send_json({"error": f"Invalid JSON payload: {str(e)}"}, 400)
                return
                
            if token != ADMIN_PASSWORD:
                self.send_json({"error": "Unauthorized"}, 401)
                return
                
            try:
                # 永続ディスクとローカルリポジトリの両方から削除を行う
                for base_dir in [BASE_FOLDER_NAME, "注文リスト管理"]:
                    target_parent = find_product_folder(base_dir, product_code, product_name)
                    if not target_parent:
                        continue
                        
                    cleaned_b = clean_folder_name(body)
                    cleaned_d = clean_folder_name(design)
                    subfolder_name = f"{cleaned_b}_{cleaned_d}"
                    print_folder = os.path.join(base_dir, target_parent, subfolder_name, "print")
                    
                    if os.path.exists(print_folder) and os.path.isdir(print_folder):
                        if filename:
                            file_path = os.path.join(print_folder, filename)
                            if os.path.exists(file_path) and os.path.isfile(file_path):
                                os.remove(file_path)
                        else:
                            for item in os.listdir(print_folder):
                                item_path = os.path.join(print_folder, item)
                                if os.path.isfile(item_path):
                                    os.remove(item_path)
                                    
                self.send_json({"status": "success"})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return
            
        else:
            self.send_error(404, "Not Found")

def run(server_class=HTTPServer, handler_class=OrderManagerHandler, port=PORT):
    init_db()  # Initialize database
    server_address = ('', port)
    httpd = server_class(server_address, handler_class)
    print(f"Starting server on http://localhost:{port}...")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
        httpd.server_close()

if __name__ == '__main__':
    run()
