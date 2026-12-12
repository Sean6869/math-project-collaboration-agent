"""Disposable server for browser state regression; never uses the classroom DB."""
import sys
import tempfile
import threading
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import platform_server as app

with tempfile.TemporaryDirectory(prefix="maple-state-test-") as directory:
    app.DATA_DIR = Path(directory)
    app.UPLOAD_DIR = app.DATA_DIR / "uploads"
    app.DB_PATH = app.DATA_DIR / "platform.db"
    app.SETUP_TOKEN_FILE = app.DATA_DIR / "setup-token.txt"
    app.init_database()
    app.initialize_platform("state_teacher", "StateTeacher#2026", count=1)
    with app.database() as db:
        db.execute("UPDATE teachers SET student_login_code='9512' WHERE username='state_teacher'")
    app.state_put("class", {"project": "状态回归项目", "currentStage": 1, "aiOpen": True, "teacherConfig": {"staticHints": ["打开任务理解表填写已知信息", "静态提示二", "静态提示三"]}})
    if os.environ.get('MPT_TEST_WORK_FEEDBACK') == '1':
        app.ark_free_chat = lambda state, group, prompt, history: ('已符合：保存了自己的方案。需修改：检查照片中的单位。下一步：自己核对单位后修改。', 1, 'ok', 'test-feedback')
    server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    app.Handler.log_message = lambda *args: None
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(f"http://127.0.0.1:{server.server_port}", flush=True)
    try:
        sys.stdin.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
