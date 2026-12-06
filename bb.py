from gevent import monkey
monkey.patch_all()

import os
import io
import sys
import socket
import argparse
import base64
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, render_template_string, send_file, request, jsonify
from flask_socketio import SocketIO, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'bi_mat_123456')
app.config['MAX_CONTENT_LENGTH'] = int(os.environ.get('MAX_UPLOAD_MB', '50')) * 1024 * 1024

socketio = SocketIO(
    app,
    async_mode='gevent',
    cors_allowed_origins="*",
    max_http_buffer_size=60 * 1024 * 1024
)

MAX_FILES = 13


def resolve_token(cli_args: list[str] | None = None) -> str:
    """Đọc tham số --token từ CLI, nếu trống thì dùng tên máy hiện tại."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--token", type=str, default="")
    args, _ = parser.parse_known_args(sys.argv[1:] if cli_args is None else cli_args)

    token = (args.token or "").strip()
    if token:
        return token

    machine_name = (
        os.environ.get("COMPUTERNAME")
        or socket.gethostname()
        or "unknown"
    ).strip()
    return machine_name or "unknown"


def get_db_connection():
    db_url = os.environ.get('DATABASE_URL')
    if not db_url:
        raise ValueError("Chưa cấu hình biến môi trường DATABASE_URL!")

    if db_url.startswith("postgres://"):
        db_url = db_url.replace("postgres://", "postgresql://", 1)

    if "sslmode" not in db_url and "localhost" not in db_url:
        sep = "&" if "?" in db_url else "?"
        db_url += f"{sep}sslmode=require"

    return psycopg2.connect(db_url)


def init_db():
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS txt_files (
                id SERIAL PRIMARY KEY,
                filename VARCHAR(255) NOT NULL,
                content BYTEA NOT NULL,
                filesize BIGINT NOT NULL,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            SELECT data_type FROM information_schema.columns
            WHERE table_name = 'txt_files' AND column_name = 'content'
        ''')
        col = cursor.fetchone()
        if col and col[0] in ('text', 'character varying'):
            cursor.execute('''
                ALTER TABLE txt_files
                ALTER COLUMN content TYPE BYTEA USING convert_to(content, 'UTF8')
            ''')
        cursor.execute('''
            ALTER TABLE txt_files
            ALTER COLUMN filesize TYPE BIGINT
        ''')
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print("[init_db error]:", repr(e), flush=True)


init_db()


@app.after_request
def add_quick_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    response.headers['Cache-Control'] = 'no-store'
    return response


def save_binary_file(filename: str, raw_bytes: bytes, filesize: int | None = None):
    clean_name = os.path.basename((filename or "file_khong_ten").strip()) or "file_khong_ten"
    if not raw_bytes:
        raise ValueError("File rỗng!")

    actual_size = int(filesize) if filesize is not None else len(raw_bytes)

    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute(
        "INSERT INTO txt_files (filename, content, filesize) VALUES (%s, %s, %s)",
        (clean_name, psycopg2.Binary(raw_bytes), actual_size)
    )
    conn.commit()

    cursor.execute("""
        DELETE FROM txt_files
        WHERE id NOT IN (
            SELECT id FROM txt_files ORDER BY id DESC LIMIT %s
        )
    """, (MAX_FILES,))
    conn.commit()

    cursor.close()
    conn.close()
    return get_recent_files()


def delete_binary_file(file_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM txt_files WHERE id = %s RETURNING id", (int(file_id),))
    deleted = cursor.fetchone()
    conn.commit()
    cursor.close()
    conn.close()
    if not deleted:
        raise FileNotFoundError("File không tồn tại trong DB")
    return get_recent_files()


def get_recent_files():
    try:
        conn = get_db_connection()
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        cursor.execute(
            "SELECT id, filename, filesize, TO_CHAR(timestamp, 'YYYY-MM-DD HH24:MI:SS') as timestamp "
            "FROM txt_files ORDER BY id DESC LIMIT %s",
            (MAX_FILES,)
        )
        rows = cursor.fetchall()
        cursor.close()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as e:
        print("[get_recent_files error]:", repr(e), flush=True)
        return []


PAGE_CSS = r"""
    :root {
        --bg-void: #06080d;
        --bg-input: #070a10;
        --border-dim: #1c2436;
        --crimson: #ff2a55;
        --crimson-glow: rgba(255, 42, 85, 0.24);
        --amber: #ff8a00;
        --cyan: #00e5ff;
        --neon-green: #00f59b;
        --text-main: #e6edf7;
        --text-muted: #7f8ca6;
    }
    * { box-sizing: border-box; }
    body {
        font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
        background-color: var(--bg-void);
        color: var(--text-main);
        margin: 0;
        padding: 26px 18px;
        min-height: 100vh;
        display: flex;
        justify-content: center;
    }
    .wrap { width: 100%; max-width: 640px; display: flex; flex-direction: column; gap: 20px; }
    .box {
        background: #0c1018;
        padding: 24px;
        border-radius: 10px;
        border: 1px solid var(--border-dim);
    }
    h2, h3 { margin: 0 0 8px 0; color: #ffffff; }
    .sub { color: var(--text-muted); font-size: 0.88em; margin-bottom: 14px; }
    .dropzone {
        border: 1.5px dashed rgba(255, 42, 85, 0.45);
        border-radius: 8px;
        padding: 22px 16px;
        text-align: center;
        cursor: pointer;
        margin-bottom: 12px;
    }
    .dropzone.dragover, .dropzone:hover {
        border-color: var(--crimson);
        box-shadow: 0 0 18px var(--crimson-glow) inset;
    }
    input[type="file"], input[type="text"], select { display: none; }
    input[type="text"], select {
        display: block;
        width: 100%;
        padding: 10px 12px;
        border-radius: 6px;
        border: 1px solid var(--border-dim);
        background: var(--bg-input);
        color: var(--text-main);
        font-family: monospace;
        font-size: 0.88em;
        margin-bottom: 10px;
    }
    label {
        display: block;
        margin: 8px 0 6px 0;
        font-family: monospace;
        font-size: 0.8em;
        color: var(--text-muted);
    }
    .meta-box {
        padding: 10px 12px;
        border-radius: 6px;
        background: var(--bg-input);
        border: 1px solid var(--border-dim);
        font-family: monospace;
        font-size: 0.8em;
        color: var(--text-muted);
    }
    .btn-row { display: flex; gap: 10px; margin-top: 14px; flex-wrap: wrap; }
    .btn {
        flex: 1;
        min-width: 120px;
        padding: 11px 14px;
        border: 1px solid transparent;
        border-radius: 6px;
        font-family: monospace;
        font-weight: 700;
        cursor: pointer;
        font-size: 0.84em;
        text-decoration: none;
        text-align: center;
    }
    .btn-primary { width: 100%; background: #c8143a; color: #fff; }
    .btn-download { background: rgba(0, 245, 155, 0.14); color: var(--neon-green); border-color: rgba(0, 245, 155, 0.35); }
    .btn-danger { background: rgba(255, 42, 85, 0.16); color: #ff6b88; border-color: rgba(255, 42, 85, 0.48); }
    .btn-refresh { background: rgba(0, 229, 255, 0.12); color: var(--cyan); border-color: rgba(0, 229, 255, 0.38); }
    .status {
        margin-top: 12px;
        padding: 10px 12px;
        border-radius: 6px;
        font-family: monospace;
        font-size: 0.82em;
        display: none;
        white-space: pre-wrap;
        word-break: break-word;
    }
    .status.ok { display: block; background: rgba(0, 245, 155, 0.09); color: var(--neon-green); border: 1px solid rgba(0, 245, 155, 0.4); }
    .status.err { display: block; background: rgba(255, 42, 85, 0.14); color: #ff6b88; border: 1px solid rgba(255, 42, 85, 0.55); }
"""


UPLOAD_PAGE_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="robots" content="noindex, nofollow">
    <title>Payload Portal // Upload</title>
    <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
    <style>""" + PAGE_CSS + r"""</style>
</head>
<body>
<div class="wrap">
    <div class="box">
        <h2>Nạp File Vào Kho Lưu Trữ</h2>
        <div class="sub">Tải file nhị phân lên cơ sở dữ liệu và quản lý danh sách.</div>

        <div id="dropzone" class="dropzone" onclick="document.getElementById('fileInput').click()">
            <div id="chosenName">[ CLICK HOẶC KÉO THẢ FILE ]</div>
            <input type="file" id="fileInput">
        </div>

        <button id="submitBtn" class="btn btn-primary" type="button">Lưu File Lên DB</button>
        <div id="statusBox" class="status"></div>
    </div>

    <div class="box">
        <h3>Quản Lý File &amp; Token</h3>
        <label for="tokenInput">Token đích (mặc định: windows nếu để trống)</label>
        <input type="text" id="tokenInput" placeholder="Ví dụ: pc17">

        <label for="fileSelect">Chọn file</label>
        <select id="fileSelect"></select>
        <div id="fileMeta" class="meta-box">-- Đang tải danh sách --</div>

        <div class="btn-row">
            <a id="dlRawBtn" class="btn btn-download" href="#">Tải file</a>
            <button id="refreshBtn" class="btn btn-refresh" type="button">Làm mới</button>
            <button id="delFileBtn" class="btn btn-danger" type="button">Xóa file</button>
        </div>
        <div id="manageStatusBox" class="status"></div>
    </div>
</div>

<script>
    const dropzone = document.getElementById('dropzone');
    const fileInput = document.getElementById('fileInput');
    const chosenName = document.getElementById('chosenName');
    const submitBtn = document.getElementById('submitBtn');
    const statusBox = document.getElementById('statusBox');
    const tokenInput = document.getElementById('tokenInput');
    const fileSelect = document.getElementById('fileSelect');
    const fileMeta = document.getElementById('fileMeta');
    const dlRawBtn = document.getElementById('dlRawBtn');
    const refreshBtn = document.getElementById('refreshBtn');
    const delFileBtn = document.getElementById('delFileBtn');
    const manageStatusBox = document.getElementById('manageStatusBox');

    let selectedFile = null;
    let currentFiles = [];

    function getActiveToken() {
        const raw = (tokenInput.value || '').trim();
        return raw || 'windows';
    }

    function formatSize(bytes) {
        const n = Number(bytes || 0);
        if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + ' MB';
        if (n >= 1024) return (n / 1024).toFixed(1) + ' KB';
        return n + ' bytes';
    }

    function showStatus(msg, isError = false) {
        statusBox.textContent = msg;
        statusBox.className = 'status ' + (isError ? 'err' : 'ok');
    }

    function showManageStatus(msg, isError = false) {
        manageStatusBox.textContent = msg;
        manageStatusBox.className = 'status ' + (isError ? 'err' : 'ok');
    }

    function setFile(file) {
        if (!file) return;
        selectedFile = file;
        chosenName.textContent = `[SELECTED] ${file.name} (${file.size} bytes)`;
        statusBox.className = 'status';
    }

    function syncSelectedMeta() {
        const item = currentFiles[fileSelect.selectedIndex];
        const tok = getActiveToken();
        if (!item) {
            fileMeta.textContent = `-- Chưa có file nào -- | TOKEN=${tok}`;
            dlRawBtn.href = '#';
            delFileBtn.disabled = true;
            return;
        }
        fileMeta.textContent = `ID #${item.id} | ${formatSize(item.filesize)} | ${item.timestamp || ''} | TOKEN=${tok}`;
        dlRawBtn.href = `/download/${item.id}`;
        delFileBtn.disabled = false;
    }

    function renderFileSelect(files, preferredFilename = '') {
        currentFiles = Array.isArray(files) ? files : [];
        fileSelect.innerHTML = '';
        if (!currentFiles.length) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '-- CHƯA CÓ FILE NÀO --';
            fileSelect.appendChild(opt);
            syncSelectedMeta();
            return;
        }
        let targetIdx = 0;
        currentFiles.forEach((f, idx) => {
            const opt = document.createElement('option');
            opt.value = String(f.id);
            opt.textContent = `${f.filename} (${formatSize(f.filesize)})`;
            fileSelect.appendChild(opt);
            if (preferredFilename && f.filename === preferredFilename) {
                targetIdx = idx;
            }
        });
        fileSelect.selectedIndex = targetIdx;
        syncSelectedMeta();
    }

    async function refreshFiles(preferredFilename = '') {
        try {
            const res = await fetch('/api/files', { cache: 'no-store' });
            if (res.ok) {
                const files = await res.json();
                renderFileSelect(files, preferredFilename);
            }
        } catch (_) {}
    }

    tokenInput.addEventListener('input', syncSelectedMeta);
    fileSelect.addEventListener('change', syncSelectedMeta);
    fileInput.addEventListener('change', (e) => setFile(e.target.files[0]));
    dropzone.addEventListener('dragover', (e) => { e.preventDefault(); dropzone.classList.add('dragover'); });
    dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
    dropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        dropzone.classList.remove('dragover');
        if (e.dataTransfer.files.length > 0) setFile(e.dataTransfer.files[0]);
    });

    submitBtn.addEventListener('click', async () => {
        if (!selectedFile) {
            showStatus('[ERR] Chưa chọn file nào!', true);
            return;
        }
        const finalName = selectedFile.name;
        submitBtn.disabled = true;
        showStatus(`[UPLOADING] Đang lưu "${finalName}"...`, false);
        try {
            const formData = new FormData();
            formData.append('file', selectedFile, finalName);
            const res = await fetch(window.location.pathname, { method: 'POST', body: formData });
            const text = await res.text();
            let data = {};
            try { data = JSON.parse(text); } catch (_) {}
            if (res.ok) {
                const savedName = data.filename || finalName;
                showStatus(`[OK] Đã lưu "${savedName}"`, false);
                selectedFile = null;
                fileInput.value = '';
                chosenName.textContent = '[ CLICK HOẶC KÉO THẢ FILE ]';
                await refreshFiles(savedName);
            } else {
                showStatus(`[ERR HTTP ${res.status}] ${data.error || text || 'Lỗi không xác định'}`, true);
            }
        } catch (err) {
            showStatus('[ERR NET] ' + err.message, true);
        } finally {
            submitBtn.disabled = false;
        }
    });

    refreshBtn.addEventListener('click', async () => {
        const item = currentFiles[fileSelect.selectedIndex];
        await refreshFiles(item ? item.filename : '');
        showManageStatus('[OK] Đã cập nhật danh sách.', false);
    });

    delFileBtn.addEventListener('click', async () => {
        const item = currentFiles[fileSelect.selectedIndex];
        if (!item) {
            showManageStatus('[ERR] Không có file nào để xóa!', true);
            return;
        }
        delFileBtn.disabled = true;
        showManageStatus(`[DELETING] Đang xóa "${item.filename}"...`, false);
        try {
            const res = await fetch(`/api/files/${item.id}`, { method: 'DELETE', cache: 'no-store' });
            const text = await res.text();
            let data = {};
            try { data = JSON.parse(text); } catch (_) {}
            if (res.ok) {
                showManageStatus(`[OK] Đã xóa "${item.filename}".`, false);
                renderFileSelect(Array.isArray(data.files) ? data.files : []);
            } else {
                showManageStatus(`[ERR HTTP ${res.status}] ${data.error || text || 'Không xóa được file'}`, true);
            }
        } catch (err) {
            showManageStatus('[ERR NET] ' + err.message, true);
        } finally {
            syncSelectedMeta();
        }
    });

    const socket = io({ transports: ['polling', 'websocket'], upgrade: true });
    socket.on('load_files', (files) => renderFileSelect(files));
    socket.on('new_file', (files) => {
        if (Array.isArray(files)) renderFileSelect(files);
        else refreshFiles();
    });

    refreshFiles();
</script>
</body>
</html>
"""


PUBLIC_HOME_HTML = """
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="robots" content="noindex, nofollow">
    <title>Payload Portal // Downloads</title>
    <script src="https://cdn.socket.io/4.7.5/socket.io.min.js"></script>
    <style>""" + PAGE_CSS + r"""</style>
</head>
<body>
<div class="wrap">
    <div class="box">
        <h2>Danh Sách File</h2>
        <div class="sub">Chọn file để tải về.</div>

        <label for="optionSelect">Chọn file</label>
        <select id="optionSelect"></select>
        <div id="optionMeta" class="meta-box">-- Đang tải danh sách --</div>

        <div class="btn-row">
            <a id="dlRawBtn" class="btn btn-download" href="#">Tải file</a>
            <button id="refreshBtn" class="btn btn-refresh" type="button">Làm mới</button>
        </div>
    </div>
</div>

<script>
    const optionSelect = document.getElementById('optionSelect');
    const optionMeta = document.getElementById('optionMeta');
    const dlRawBtn = document.getElementById('dlRawBtn');
    const refreshBtn = document.getElementById('refreshBtn');
    let latestFiles = [];

    function formatSize(bytes) {
        const n = Number(bytes || 0);
        if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(2) + ' MB';
        if (n >= 1024) return (n / 1024).toFixed(1) + ' KB';
        return n + ' bytes';
    }

    function syncSelectedOption() {
        const item = latestFiles[optionSelect.selectedIndex];
        if (!item) {
            optionMeta.textContent = '-- Chưa có file nào trong database --';
            dlRawBtn.href = '#';
            return;
        }
        optionMeta.textContent = `ID #${item.id} | ${formatSize(item.filesize)} | ${item.timestamp || ''}`;
        dlRawBtn.href = `/download/${item.id}`;
    }

    async function refreshFilesFromApi(keepSelectedId = null) {
        refreshBtn.disabled = true;
        try {
            const res = await fetch('/api/files', { cache: 'no-store' });
            if (res.ok) {
                const files = await res.json();
                renderOptions(files, keepSelectedId);
            }
        } catch (_) {}
        finally {
            refreshBtn.disabled = false;
        }
    }

    function renderOptions(files, keepSelectedId = null) {
        latestFiles = Array.isArray(files) ? files : [];
        optionSelect.innerHTML = '';
        if (!latestFiles.length) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '-- CHƯA CÓ FILE NÀO TRONG DATABASE --';
            optionSelect.appendChild(opt);
            syncSelectedOption();
            return;
        }
        let selectedIdx = 0;
        latestFiles.forEach((file, idx) => {
            const opt = document.createElement('option');
            opt.value = String(file.id);
            opt.textContent = `${file.filename} (${formatSize(file.filesize)})`;
            optionSelect.appendChild(opt);
            if (keepSelectedId !== null && Number(file.id) === Number(keepSelectedId)) {
                selectedIdx = idx;
            }
        });
        optionSelect.selectedIndex = selectedIdx;
        syncSelectedOption();
    }

    refreshFilesFromApi();

    const socket = io({ transports: ['polling', 'websocket'], upgrade: true });
    socket.on('load_files', renderOptions);
    socket.on('new_file', (files) => {
        if (Array.isArray(files)) renderOptions(files);
        else refreshFilesFromApi();
    });

    optionSelect.addEventListener('change', syncSelectedOption);
    refreshBtn.addEventListener('click', () => {
        const currentItem = latestFiles[optionSelect.selectedIndex];
        refreshFilesFromApi(currentItem ? currentItem.id : null);
    });
</script>
</body>
</html>
"""


@app.route('/', methods=['GET'])
def index_home():
    return render_template_string(PUBLIC_HOME_HTML)


@app.route('/upload/', methods=['GET', 'POST'])
@app.route('/upload', methods=['GET', 'POST'])
def upload_page():
    if request.method == 'GET':
        return render_template_string(UPLOAD_PAGE_HTML)

    try:
        if 'file' in request.files:
            f = request.files['file']
            if not f or not f.filename:
                return jsonify({"error": "Chưa chọn file"}), 400
            raw = f.read()
            files = save_binary_file(f.filename, raw, len(raw))
            socketio.emit('new_file', files)
            return jsonify({"message": "OK", "filename": f.filename}), 201

        data = request.get_json(silent=True) or {}
        filename = data.get('filename', 'file_khong_ten')
        if 'content_b64' in data:
            raw = base64.b64decode(data['content_b64'])
        else:
            raw = (data.get('content') or '').encode('utf-8')
        files = save_binary_file(filename, raw, data.get('filesize'))
        socketio.emit('new_file', files)
        return jsonify({"message": "OK", "filename": filename}), 201
    except Exception as e:
        print("[upload error]:", repr(e), flush=True)
        return jsonify({"error": str(e)}), 500


@app.route('/uploaded/')
@app.route('/uploaded')
def uploaded_list_page():
    return render_template_string(PUBLIC_HOME_HTML)


@app.route('/uploaded/api/files')
@app.route('/api/files')
def api_files():
    return jsonify(get_recent_files())


@app.route('/api/files/<int:file_id>', methods=['DELETE'])
def api_delete_file(file_id):
    try:
        files = delete_binary_file(file_id)
        socketio.emit('new_file', files)
        return jsonify({"message": "DELETED", "files": files}), 200
    except FileNotFoundError as e:
        return jsonify({"error": str(e)}), 404
    except Exception as e:
        print("[delete_file error]:", repr(e), flush=True)
        return jsonify({"error": str(e)}), 500


@app.route('/uploaded/download/<int:file_id>')
@app.route('/download/<int:file_id>')
def download_file(file_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT filename, content FROM txt_files WHERE id = %s", (file_id,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()

        if row:
            filename, raw = row
            return send_file(
                io.BytesIO(bytes(raw)),
                as_attachment=True,
                download_name=filename,
                mimetype='application/octet-stream'
            )
    except Exception as e:
        print("[download_file error]:", repr(e), flush=True)
    return "File không tồn tại", 404


@socketio.on('connect')
def handle_connect():
    emit('load_files', get_recent_files())


@socketio.on('upload_file')
def handle_upload_socket(data):
    filename = data.get('filename', 'file_khong_ten')
    filesize = data.get('filesize')
    try:
        if 'content_b64' in data:
            raw = base64.b64decode(data['content_b64'])
        else:
            raw = (data.get('content') or '').encode('utf-8')
        files = save_binary_file(filename, raw, filesize)
        emit('new_file', files, broadcast=True)
    except Exception as e:
        print("[socket upload error]:", repr(e), flush=True)
        emit('error_msg', {'error': str(e)})


if __name__ == '__main__':
    active_token = resolve_token()
    print(f"[startup] active_token={active_token}", flush=True)
    port = int(os.environ.get("PORT", 5000))
    socketio.run(app, host='0.0.0.0', port=port, debug=False)
