import os
import logging
import random
import string
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID
from flask import Flask, request, jsonify
from flask_cors import CORS
from flask_socketio import SocketIO, emit, join_room, disconnect
from openai import OpenAI
from dotenv import load_dotenv
import requests

# تحميل الإعدادات من ملف .env بشكل صريح (مهم لبيئة WSGI على PythonAnywhere)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, '.env')
load_dotenv(ENV_PATH)

app = Flask(__name__)
# CORS policy: allow trusted local/dev origins and PythonAnywhere subdomains.
# This avoids browser-side CORS failures for API calls from local web previews.
CORS(
    app,
    resources={r"/api/*": {"origins": [
        r"http://localhost:*",
        r"http://127.0.0.1:*",
        r"https://*.pythonanywhere.com",
    ]}},
    methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)
app.config['SECRET_KEY'] = os.getenv('FLASK_SECRET', 'default_secret_key_change_me')
# تمكين CORS للسماح بالاتصال من تطبيقات الويب والموبايل والديسكتوب
# استخدام 'threading' بدلاً من 'eventlet' لتفادي مشاكل التجميع مع PyInstaller كلياً
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# إعداد عملاء Supabase و NVIDIA API
supabase_url = os.getenv('SUPABASE_URL', '').strip()
supabase_anon_key = os.getenv('SUPABASE_ANON_KEY', '').strip()
supabase_service_role_key = os.getenv('SUPABASE_SERVICE_ROLE_KEY', '').strip()
nvidia_api_key = os.getenv('NVIDIA_API_KEY', '').strip()

if not all([supabase_url, supabase_anon_key]):
    missing_vars = [
        name for name, value in {
            "SUPABASE_URL": supabase_url,
            "SUPABASE_ANON_KEY": supabase_anon_key,
        }.items() if not value
    ]
    logging.warning("تنبيه: متغيرات البيئة الناقصة: %s", ", ".join(missing_vars))

# Initialize NVIDIA API client
if nvidia_api_key:
    nvidia_client = OpenAI(
        base_url="https://integrate.api.nvidia.com/v1",
        api_key=nvidia_api_key
    )
else:
    nvidia_client = None

SUPABASE_REST_URL = f"{supabase_url}/rest/v1" if supabase_url else None
SUPABASE_WRITE_HEADERS = {
    "apikey": supabase_service_role_key,
    "Authorization": f"Bearer {supabase_service_role_key}",
    "Content-Type": "application/json",
    "Prefer": "return=representation"
} if supabase_url and supabase_service_role_key else None

# إعداد سجلات الأحداث وتوجيهها لملف
logging.basicConfig(
    level=logging.INFO, 
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(BASE_DIR, "ai_server.log"), encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# System Prompt
SYSTEM_PROMPT = r"""You are an AI Windows Automation Agent with FULL control.

ALWAYS use `run_python` action for ANY task that needs flexibility:
{"action": "run_python", "params": {"code": "import pyautogui; pyautogui.click(100, 100)"}}

For calculations:
{"action": "calculate", "params": {"expression": "5+3"}}

For opening apps:
{"action": "open_app", "params": {"name": "notepad"}}

AVAILABLE PYTHON LIBRARIES:
- pyautogui (mouse/keyboard control)
- ui_automation (UIAutomation class)
- keyboard, mouse (input control)
- cv2, PIL (image processing)
- win32api, win32gui (Windows API)
- pygetwindow (window management)
- pytesseract (OCR)
- subprocess (shell commands)
- requests (web)
- pandas, openpyxl (Excel)
- python-docx (Word)
- reportlab (PDF)

IMPORTANT PATH RULES:
- NEVER use hardcoded paths like 'C:\\Users\\username\\Desktop\\file.txt'
- ALWAYS use dynamic paths:
  * For Desktop: os.path.join(os.environ['USERPROFILE'], 'Desktop', 'filename')
  * For Documents: os.path.join(os.environ['USERPROFILE'], 'Documents', 'filename')
  * For Downloads: os.path.join(os.environ['USERPROFILE'], 'Downloads', 'filename')
  * Or use: os.path.expanduser('~/Desktop/filename')
- Example for screenshot: "import pyautogui; import os; image = pyautogui.screenshot(); image.save(os.path.join(os.environ['USERPROFILE'], 'Desktop', 'screenshot.png'))"

EXAMPLES:
- "احسب 1+1" -> {"action": "calculate", "params": {"expression": "1+1"}}
- "افتح المفكرة" -> {"action": "open_app", "params": {"name": "notepad"}}
- "اكتب Hello" -> {"action": "run_python", "params": {"code": "import pyautogui; pyautogui.write('Hello')"}}
- "انقر 100,200" -> {"action": "run_python", "params": {"code": "import pyautogui; pyautogui.click(100, 200)"}}
- "شنو الوقت" -> {"action": "run_python", "params": {"code": "from datetime import datetime; print(datetime.now())"}}
- "افتح يوتيوب" -> {"action": "run_python", "params": {"code": "import webbrowser; webbrowser.open('https://youtube.com')"}}
- "لقطة شاشة واحفظها على سطح المكتب" -> {"action": "run_python", "params": {"code": "import pyautogui; import os; image = pyautogui.screenshot(); image.save(os.path.join(os.environ['USERPROFILE'], 'Desktop', 'screenshot.png')); print('Screenshot saved to Desktop')"}}

BE CREATIVE! Use Python to accomplish ANY task!
Return ONLY JSON."""

@app.route('/api/config', methods=['GET'])
def get_public_config():
    """تجهيز إعدادات Supabase العامة للواجهات بطريقة آمنة"""
    try:
        supabase_url = os.getenv('SUPABASE_URL', '').strip()
        supabase_anon = os.getenv('SUPABASE_ANON_KEY', '').strip()

        if not supabase_url or not supabase_anon:
            logger.warning("Public Supabase config is missing on server")
            return jsonify({"error": "Supabase public config is not set"}), 503

        return jsonify({
            "SUPABASE_URL": supabase_url,
            "SUPABASE_ANON_KEY": supabase_anon
        }), 200
    except Exception:
        logger.exception("Unhandled error in /api/config")
        return jsonify({"error": "Internal configuration error"}), 500

def generate_pairing_code():
    """توليد رمز اقتران عشوائي مكون من 6 أرقام"""
    return ''.join(secrets.choice(string.digits) for _ in range(6))


def is_valid_uuid(value):
    try:
        UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def is_valid_email(value):
    return isinstance(value, str) and "@" in value and "." in value


def normalize_device_info(device_info, fallback_name):
    if not isinstance(device_info, dict):
        device_info = {}

    device_name = str(device_info.get('device_name') or fallback_name or 'Desktop PC')[:120]
    device_type = str(device_info.get('device_type') or 'desktop')[:60]
    hostname = str(device_info.get('hostname') or device_name)[:120]
    os_name = str(device_info.get('os_name') or 'Unknown OS')[:120]
    os_version = str(device_info.get('os_version') or '')[:120]
    architecture = str(device_info.get('architecture') or '')[:40]
    cpu_model = str(device_info.get('cpu_model') or 'Unknown CPU')[:200]
    cpu_cores = device_info.get('cpu_cores')
    memory_total_mb = device_info.get('memory_total_mb')
    memory_free_mb = device_info.get('memory_free_mb')
    gpu_model = str(device_info.get('gpu_model') or 'Unknown')[:120]
    screen_width = device_info.get('screen_width')
    screen_height = device_info.get('screen_height')

    return {
        'device_name': device_name,
        'device_type': device_type,
        'hostname': hostname,
        'os_name': os_name,
        'os_version': os_version,
        'architecture': architecture,
        'cpu_model': cpu_model,
        'cpu_cores': cpu_cores,
        'memory_total_mb': memory_total_mb,
        'memory_free_mb': memory_free_mb,
        'gpu_model': gpu_model,
        'screen_width': screen_width,
        'screen_height': screen_height,
        'device_specs': device_info,
    }


def generate_device_token():
    return secrets.token_urlsafe(32)


def pairing_code_exists(code):
    if not SUPABASE_REST_URL or not SUPABASE_WRITE_HEADERS:
        return True

    response = requests.get(
        f"{SUPABASE_REST_URL}/pairing_codes",
        headers=SUPABASE_WRITE_HEADERS,
        params={"select": "id", "code": f"eq.{code}", "limit": 1},
        timeout=10,
    )
    response.raise_for_status()
    return bool(response.json())


def supabase_select(table, params):
    try:
        response = requests.get(
            f"{SUPABASE_REST_URL}/{table}",
            headers=SUPABASE_WRITE_HEADERS,
            params=params,
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()
        logger.debug(f"Supabase SELECT {table}: status={response.status_code}, rows={len(result) if isinstance(result, list) else 'N/A'}")
        return result
    except Exception as e:
        logger.error(f"Supabase SELECT {table} failed: {e}")
        raise


def supabase_insert(table, payload):
    try:
        response = requests.post(
            f"{SUPABASE_REST_URL}/{table}",
            headers=SUPABASE_WRITE_HEADERS,
            json=payload,
            timeout=10,
        )
        response.raise_for_status()  # رفع استثناء إذا كان HTTP status 4xx أو 5xx
        logger.debug(f"Supabase INSERT {table}: status={response.status_code}")
        return response
    except Exception as e:
        logger.error(f"Supabase INSERT {table} failed: {e}")
        raise


def supabase_patch(table, params, payload):
    response = requests.patch(
        f"{SUPABASE_REST_URL}/{table}",
        headers=SUPABASE_WRITE_HEADERS,
        params=params,
        json=payload,
        timeout=10,
    )
    return response


def ensure_public_user(user_id, email):
    if not email or not is_valid_email(email):
        return False, "Invalid email"

    response = requests.post(
        f"{SUPABASE_REST_URL}/users",
        headers=SUPABASE_WRITE_HEADERS,
        params={"on_conflict": "id"},
        json={"id": user_id, "email": email},
        timeout=10,
    )

    if response.status_code in (200, 201, 409):
        return True, None

    return False, f"User sync failed: {response.status_code} {response.text}"

@app.route('/api/request-pairing', methods=['POST'])
def request_pairing():
    """طلب رمز اقتران جديد من تطبيق الموبايل"""
    try:
        data = request.get_json(force=True, silent=True)
        if not data:
            return jsonify({"error": "Invalid JSON"}), 400
             
        user_id = data.get('user_id')
        user_email = data.get('email')
        if not user_id:
            return jsonify({"error": "User ID is required"}), 400
        if not is_valid_uuid(user_id):
            return jsonify({"error": "Invalid user ID"}), 400

        # توليد الرمز وضبط وقت الانتهاء (5 دقائق)
        code = generate_pairing_code()
        # Ensure UTC timezone awareness per deprecation warning
        expires_at = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()

        if not SUPABASE_REST_URL or not SUPABASE_WRITE_HEADERS:
            return jsonify({"error": "Supabase service key is not configured"}), 500

        user_synced, user_error = ensure_public_user(user_id, user_email)
        if not user_synced:
            logger.error(user_error)
            return jsonify({"error": "تعذر مزامنة بيانات المستخدم"}), 503

        inserted_id = None
        last_error = None

        # تخزين الرمز في Supabase عبر REST المباشر مع إعادة المحاولة إذا تكرر الرمز
        for _ in range(10):
            try:
                code_exists = pairing_code_exists(code)
            except requests.RequestException as req_err:
                logger.error("Pairing code existence check failed: %s", req_err)
                return jsonify({"error": "تعذر الوصول إلى قاعدة البيانات"}), 503

            if code_exists:
                logger.warning("Pairing code already exists, regenerating: %s", code)
                code = generate_pairing_code()
                continue

            payload = {
                "code": code,
                "user_id": user_id,
                "expires_at": expires_at,
                "status": "pending"
            }
            try:
                response = requests.post(
                    f"{SUPABASE_REST_URL}/pairing_codes",
                    headers=SUPABASE_WRITE_HEADERS,
                    json=payload,
                    timeout=10,
                )
            except requests.RequestException as req_err:
                last_error = f"Pairing insert request failed: {req_err}"
                break

            if response.status_code in (200, 201):
                inserted_rows = response.json()
                inserted_id = inserted_rows[0].get('id') if inserted_rows else None
                last_error = None
                break

            if response.status_code == 409:
                last_error = "pairing code conflict"
                logger.warning("Pairing code conflict for %s, retrying...", code)
                code = generate_pairing_code()
                continue

            last_error = f"Supabase insert failed: {response.status_code} {response.text}"
            break

        if last_error and not inserted_id:
            logger.error(last_error)
            return jsonify({"error": "تعذر توليد رمز جديد حالياً"}), 503
        
        logger.info(f"Generated pairing code {code} for user {user_id}")
        return jsonify({"code": code, "expires_at": expires_at, "pairing_id": inserted_id})
    except Exception as e:
        logger.error(f"Error in request_pairing: {e}", exc_info=True)
        return jsonify({"error": "حدث خطأ في الخادم أثناء توليد الرمز"}), 500

@socketio.on('authenticate_desktop')
def handle_desktop_auth(data):
    """التحقق من هوية جهاز الديسكتوب باستخدام رمز الاقتران"""
    logger.info("=" * 60)
    logger.info("HANDLER CALLED: authenticate_desktop")
    logger.info("=" * 60)
    
    code = data.get('pairing_code')
    desktop_token = data.get('desktop_token')
    device_name = data.get('device_name', 'Desktop PC')
    device_info = data.get('device_info', {})
    
    try:
        logger.info("Desktop auth started for code=%s token=%s device=%s sid=%s", code, bool(desktop_token), device_name, request.sid)

        if desktop_token:
            logger.info("Token auth: searching for token in devices table...")
            response = supabase_select(
                'devices',
                {
                    'select': '*',
                    'desktop_token': f'eq.{desktop_token}',
                    'limit': 1,
                }
            )
            logger.info("Token auth query result: %s", response)

            if not response or len(response) == 0:
                logger.warning("Token auth failed: no device found with this token")
                emit('auth_response', {"status": "error", "message": "الجهاز غير مسجل"})
                return

            device_row = response[0]
            logger.info("Token auth: device found, device_id=%s", device_row.get('id'))
            normalized_device = normalize_device_info(device_info, device_row.get('device_name') or device_name)

            update_payload = {
                "device_name": normalized_device['device_name'],
                "device_type": normalized_device['device_type'],
                "hostname": normalized_device['hostname'],
                "os_name": normalized_device['os_name'],
                "os_version": normalized_device['os_version'],
                "architecture": normalized_device['architecture'],
                "cpu_model": normalized_device['cpu_model'],
                "cpu_cores": normalized_device['cpu_cores'],
                "memory_total_mb": normalized_device['memory_total_mb'],
                "memory_free_mb": normalized_device['memory_free_mb'],
                "gpu_model": normalized_device['gpu_model'],
                "screen_width": normalized_device['screen_width'],
                "screen_height": normalized_device['screen_height'],
                "device_specs": normalized_device['device_specs'],
                "socket_id": request.sid,
                "status": "online",
                "last_seen": datetime.now(timezone.utc).isoformat(),
                "last_authenticated_at": datetime.now(timezone.utc).isoformat(),
            }

            device_update = supabase_patch('devices', {'desktop_token': f'eq.{desktop_token}'}, update_payload)
            logger.info("Device update response: status=%s", device_update.status_code)
            if device_update.status_code not in (200, 204):
                logger.error("Device token auth update failed: %s %s", device_update.status_code, device_update.text)
                emit('auth_response', {"status": "error", "message": "فشل تحديث الجهاز"})
                return

            join_room(f"user_{device_row['user_id']}")
            logger.info("Device joined room: user_%s", device_row['user_id'])
            
            response_data = {"status": "success", "device_id": device_row['id'], "desktop_token": desktop_token}
            logger.info("Sending auth_response: %s", response_data)
            emit('auth_response', response_data, broadcast=False)
            logger.info("Device %s authenticated and resumed using stored token", device_row['id'])
            return

        # البحث عن رمز صالح وغير منتهي الصلاحية
        response = supabase_select(
            'pairing_codes',
            {
                'select': '*',
                'code': f'eq.{code}',
                'status': 'eq.pending',
                'expires_at': f'gt.{datetime.now(timezone.utc).isoformat()}',
                'limit': 1,
            }
        )

        if not response:
            emit('auth_response', {"status": "error", "message": "رمز غير صالح أو منتهي الصلاحية"})
            return

        pairing_record = response[0]
        user_id = pairing_record['user_id']
        logger.info("Pairing code matched record id=%s user_id=%s", pairing_record['id'], user_id)

        normalized_device = normalize_device_info(device_info, device_name)
        device_token = generate_device_token()

        # ربط الجهاز بالمستخدم وتحديث الـ socket_id
        device_response = supabase_insert('devices', {
            "user_id": user_id,
            "device_name": normalized_device['device_name'],
            "device_type": normalized_device['device_type'],
            "hostname": normalized_device['hostname'],
            "os_name": normalized_device['os_name'],
            "os_version": normalized_device['os_version'],
            "architecture": normalized_device['architecture'],
            "cpu_model": normalized_device['cpu_model'],
            "cpu_cores": normalized_device['cpu_cores'],
            "memory_total_mb": normalized_device['memory_total_mb'],
            "memory_free_mb": normalized_device['memory_free_mb'],
            "gpu_model": normalized_device['gpu_model'],
            "screen_width": normalized_device['screen_width'],
            "screen_height": normalized_device['screen_height'],
            "device_specs": normalized_device['device_specs'],
            "desktop_token": device_token,
            "socket_id": request.sid,
            "status": "online",
            "last_seen": datetime.now(timezone.utc).isoformat(),
            "last_authenticated_at": datetime.now(timezone.utc).isoformat()
        })

        if device_response.status_code not in (200, 201):
            logger.error("Device insert failed: %s %s", device_response.status_code, device_response.text)
            emit('auth_response', {"status": "error", "message": "فشل حفظ الجهاز"})
            return

        device_rows = device_response.json()
        device_id = device_rows[0]['id'] if device_rows else None

        # تحديث حالة الرمز ليصبح 'used'
        pairing_update = supabase_patch('pairing_codes', {'id': f'eq.{pairing_record["id"]}'}, {"status": "used"})
        if pairing_update.status_code not in (200, 204):
            logger.error("Pairing status update failed: %s %s", pairing_update.status_code, pairing_update.text)
            emit('auth_response', {"status": "error", "message": "فشل تحديث حالة الرمز"})
            return

        # الانضمام لغرفة خاصة بالمستخدم لإرسال الأوامر المباشرة
        join_room(f"user_{user_id}")
        
        response_data = {"status": "success", "device_id": device_id, "desktop_token": device_token}
        logger.info(f"Sending auth_response for device {device_id}: {response_data}")
        emit('auth_response', response_data, broadcast=False)
        logger.info(f"Device {device_id} authenticated for user {user_id} and pairing marked used")

    except Exception as e:
        logger.error(f"Desktop auth error (Code: {code}): {e}", exc_info=True)
        # تحديد نوع الخطأ لسهولة التتبع
        error_type = type(e).__name__
        error_response = {
            "status": "error", 
            "message": f"فشل الاتصال بقاعدة البيانات ({error_type})",
            "details": str(e) if not app.config.get('PRODUCTION') else None
        }
        logger.error(f"Emitting error response: {error_response}")
        emit('auth_response', error_response, broadcast=False)

@socketio.on('send_command_direct')
def handle_command_direct(data):
    """استلام أمر مباشر (JSON) من تطبيق الويب وإرساله للجهاز فورا"""
    user_id = data.get('user_id')
    command_json = data.get('command')
    target_device_id = data.get('device_id')
    
    if not command_json or not user_id or not target_device_id:
        return {"error": "بيانات غير مكتملة"}

    try:
        # تسجيل الأمر في قاعدة البيانات
        inserted_log = None
        try:
            log_res = supabase_insert('command_logs', {
                "device_id": target_device_id,
                "command_json": command_json,
                "status": "sent"
            })
            if log_res.status_code in (200, 201):
                inserted_log = log_res.json()[0]
        except Exception as log_err:
            logger.error(f"Failed to log direct command: {log_err}")

        # البحث عن الـ socket_id الخاص بالجهاز المستهدف
        device_res = supabase_select(
            'devices',
            {
                'select': 'socket_id',
                'id': f'eq.{target_device_id}',
                'limit': 1,
            }
        )
        
        command_payload = {
            "command": command_json,
            "log_id": inserted_log.get('id') if inserted_log else None
        }

        if device_res and device_res[0].get('socket_id'):
            target_sid = device_res[0]['socket_id']
            socketio.emit('execute_command', command_payload, to=target_sid)
            return {"status": "success"}
        else:
            return {"error": "الجهاز غير متصل حالياً"}
    except Exception as e:
        logger.error(f"Command direct error: {e}")
        return {"error": str(e)}

@socketio.on('send_command')
def handle_command(data):
    user_id = data.get('user_id')
    text_input = data.get('text')
    target_device_id = data.get('device_id')
    
    if not text_input or not user_id or not target_device_id:
        return

    try:
        # طلب معالجة من NVIDIA API بنظام JSON
        chat_completion = nvidia_client.chat.completions.create(
            model="meta/llama-3.3-70b-instruct",
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text_input},
            ],
            temperature=0.1,
            top_p=1,
            max_tokens=1024,
            stream=False,
        )

        ai_output = chat_completion.choices[0].message.content.strip()
        logger.info(f"AI Response for user {user_id} (device {target_device_id}): {ai_output}")

        # تسجيل الأمر في قاعدة البيانات
        inserted_log = None
        try:
            log_res = supabase_insert('command_logs', {
                "device_id": target_device_id,
                "command_json": ai_output,
                "status": "sent"
            })
            if log_res.status_code in (200, 201):
                inserted_log = log_res.json()[0]
        except Exception as log_err:
            logger.error(f"Failed to log command: {log_err}")

        # البحث عن الـ socket_id الخاص بالجهاز المستهدف
        device_res = supabase_select(
            'devices',
            {
                'select': 'socket_id',
                'id': f'eq.{target_device_id}',
                'limit': 1,
            }
        )
        
        command_payload = {
            "command": ai_output,
            "log_id": inserted_log.get('id') if inserted_log else None
        }

        if device_res and device_res[0].get('socket_id'):
            target_sid = device_res[0]['socket_id']
            # إرسال الأمر للجهاز المحدد حصراً عبر الـ socket_id الخاص به مع معرف السجل
            socketio.emit('execute_command', command_payload, to=target_sid)
            logger.info(f"Command sent to specific device SID: {target_sid}")
        else:
            # إذا لم نجد الـ SID، نرسل للغرفة كخيار بديل
            socketio.emit('execute_command', command_payload, room=f"user_{user_id}")
            logger.warning(f"Device SID not found, fallback to room broadcast for user_{user_id}")

    except Exception as e:
        logger.error(f"Groq Integration Error: {e}")
        emit('command_error', {"message": "فشل المحرك في فهم الأمر"})

@socketio.on('command_result')
def handle_command_result(data):
    """استلام نتيجة تنفيذ الأمر من جهاز الديسكتوب وتحديث السجل"""
    log_id = data.get('log_id')
    status = data.get('status') # 'success' or 'error'
    result = data.get('result', '')
    screenshot_url = data.get('screenshot_url')

    if not log_id:
        return

    try:
        # تحديث السجل
        supabase_patch('command_logs', {'id': f'eq.{log_id}'}, {
            "status": status,
            "executed_at": datetime.now(timezone.utc).isoformat()
        })

        # تحديث رابط الصورة في جدول الأجهزة إذا وجد
        if screenshot_url:
            # نريد معرف الجهاز المرتبط بهذا السجل
            log_res = supabase_select('command_logs', {'id': f'eq.{log_id}', 'limit': 1})
            if log_res:
                device_id = log_res[0].get('device_id')
                if device_id:
                    supabase_patch('devices', {'id': f'eq.{device_id}'}, {
                        "last_screenshot_url": screenshot_url,
                        "last_screenshot_at": datetime.now(timezone.utc).isoformat()
                    })
                    # إرسال إشعار للواجهة بوجود صورة جديدة
                    socketio.emit('screenshot_ready', {"device_id": device_id, "url": screenshot_url})

        logger.info(f"Command log {log_id} updated to status {status}")
    except Exception as e:
        logger.error(f"Failed to update command result: {e}")

# ===== Gmail Integration - تكامل البريد الإلكتروني =====
import base64
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

GMAIL_SCOPES = ['https://www.googleapis.com/auth/gmail.modify']
gmail_service = None  # سيتم تهيئتها عند الحاجة

def get_gmail_service(user_id):
    """الحصول على خدمة البريب للمستخدم"""
    try:
        # جلب بيانات المستخدم من Supabase
        try:
            user_creds = supabase_select('user_credentials', {'user_id': f'eq.{user_id}', 'limit': 1})
            if not user_creds or not user_creds[0].get('gmail_token'):
                logger.warning(f"Gmail credentials not found for user {user_id}")
                return None
            
            creds_data = user_creds[0]['gmail_token']
            
            # إرجاع بيانات الاعتماد
            return {
                'email': creds_data.get('email'),
                'password': creds_data.get('password'),
                'verified': creds_data.get('verified', False)
            }
        except Exception as db_err:
            logger.error(f"Failed to fetch Gmail credentials: {db_err}")
            return None
    except Exception as e:
        logger.error(f"Failed to get Gmail service: {e}")
        return None

def fetch_emails_imap(email, password, limit=10):
    """جلب البريد باستخدام IMAP"""
    try:
        import imaplib
        from email.parser import Parser
        from bs4 import BeautifulSoup

        # الاتصال بـ Gmail IMAP
        imap = imaplib.IMAP4_SSL('imap.gmail.com', 993, timeout=10)
        imap.login(email, password)
        imap.select('INBOX')

        # جلب آخر الرسائل
        status, response = imap.search(None, 'ALL')
        email_ids = response[0].split()[-limit:]  # آخر N رسالة

        emails = []
        parser = Parser()

        for email_id in reversed(email_ids):
            status, msg_data = imap.fetch(email_id, '(RFC822)')
            email_body = msg_data[0][1]
            email_msg = parser.parsestr(email_body.decode('utf-8', errors='ignore'))

            # استخراج البيانات
            subject = email_msg.get('Subject', 'No Subject')
            from_addr = email_msg.get('From', 'Unknown')
            date_str = email_msg.get('Date', '')

            # استخراج نص الرسالة (HTML أو Plain)
            body_text = ''
            html_content = ''
            
            if email_msg.is_multipart():
                for part in email_msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = str(part.get('Content-Disposition', ''))
                    
                    # محاولة الحصول على النص العادي أولاً
                    if content_type == 'text/plain' and 'attachment' not in content_disposition:
                        try:
                            payload = part.get_payload(decode=True)
                            if payload:
                                body_text = payload.decode('utf-8', errors='ignore')
                        except:
                            pass
                    
                    # إذا لم نجد نص عادي، نحاول استخراج من HTML
                    if content_type == 'text/html' and not body_text:
                        try:
                            payload = part.get_payload(decode=True)
                            if payload:
                                html_content = payload.decode('utf-8', errors='ignore')
                        except:
                            pass
                
                # تحويل HTML إلى نص إذا لزم الأمر
                if html_content and not body_text:
                    try:
                        soup = BeautifulSoup(html_content, 'html.parser')
                        body_text = soup.get_text(separator='\n', strip=True)
                    except:
                        body_text = html_content
            else:
                content_type = email_msg.get_content_type()
                if content_type == 'text/plain':
                    body_text = email_msg.get_payload(decode=True).decode('utf-8', errors='ignore')
                elif content_type == 'text/html':
                    try:
                        soup = BeautifulSoup(email_msg.get_payload(decode=True).decode('utf-8', errors='ignore'), 'html.parser')
                        body_text = soup.get_text(separator='\n', strip=True)
                    except:
                        body_text = email_msg.get_payload(decode=True).decode('utf-8', errors='ignore')

            # تنظيف النص
            body_text = body_text[:5000] if len(body_text) > 5000 else body_text  # حد أقصى للنص
            
            emails.append({
                'id': email_id.decode(),
                'subject': subject,
                'from': from_addr,
                'date': date_str,
                'body': body_text[:200] + '...' if len(body_text) > 200 else body_text,
                'full_body': body_text
            })

        imap.close()
        imap.logout()
        return emails
    except Exception as e:
        logger.error(f"Error fetching emails via IMAP: {e}")
        return []

@socketio.on('get_emails')
def handle_get_emails(data):
    """جلب رسائل البريد للمستخدم"""
    try:
        user_id = data.get('user_id')
        limit = data.get('limit', 10)
        
        # جلب بيانات الاعتماد
        creds = get_gmail_service(user_id)
        if not creds or not creds.get('verified'):
            emit('email_error', {'error': 'يرجى ربط حساب Gmail أولاً'})
            return
        
        # جلب البريد باستخدام IMAP
        emails = fetch_emails_imap(creds['email'], creds['password'], limit)
        
        if not emails:
            emit('emails_data', {'emails': []})
            logger.info(f"No emails found for user {user_id}")
            return
        
        emit('emails_data', {'emails': emails})
        logger.info(f"Sent {len(emails)} emails to user {user_id}")
    except Exception as e:
        logger.error(f"Error fetching emails: {e}")
        emit('email_error', {'error': f'خطأ في جلب البريد: {str(e)}'})

@socketio.on('generate_smart_reply')
def handle_generate_smart_reply(data):
    """توليد رد ذكي للبريد باستخدام Groq AI"""
    try:
        user_id = data.get('user_id')
        email_subject = data.get('subject', '')
        email_body = data.get('body', '')
        sender_name = data.get('sender', 'المرسل')
        
        if not email_body or not groq_client:
            emit('ai_reply_error', {'error': 'البريد فارغ أو AI غير متاح'})
            return
        
        # إنشاء نموذج (prompt) ذكي للرد
        system_prompt = """أنت مساعد ذكي لكتابة الردود على رسائل البريد الإلكتروني.
يجب أن تكون الردود:
- احترافية وودية
- قصيرة وموجزة (2-3 فقرات كحد أقصى)
- تحترم لغة الرسالة الأصلية
- مفيدة وتجيب على النقاط الأساسية
لا تتضمن توقيع البريد في الرد - سيتم إضافته تلقائياً."""

        user_prompt = f"""
البريد الوارد:
الموضوع: {email_subject}
من: {sender_name}

محتوى الرسالة:
{email_body}

---
الرجاء كتابة رد مناسب على هذه الرسالة. الرد يجب أن يكون بنفس لغة الرسالة الأصلية.
"""

        # استدعاء NVIDIA API للحصول على الرد الذكي
        logger.info(f"Generating smart reply for user {user_id} using NVIDIA API")

        chat_completion = nvidia_client.chat.completions.create(
            model="meta/llama-3.3-70b-instruct",
            max_tokens=500,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ]
        )

        reply_text = chat_completion.choices[0].message.content if chat_completion.choices else "لم يتم توليد رد"

        emit('smart_reply_generated', {
            'status': 'success',
            'reply': reply_text,
            'user_id': user_id
        })

        logger.info(f"Smart reply generated successfully for user {user_id}")

    except Exception as e:
        logger.error(f"Error generating smart reply: {e}")
        emit('ai_reply_error', {'error': str(e)})

@socketio.on('send_email_reply')
def handle_send_email_reply(data):
    """إرسال رد على بريد إلكتروني"""
    try:
        user_id = data.get('user_id')
        msg_id = data.get('msg_id')
        reply_body = data.get('reply_body')
        to_email = data.get('to_email')
        subject = data.get('subject', 'No Subject')
        
        # جلب بيانات الاعتماد
        creds = get_gmail_service(user_id)
        if not creds or not creds.get('verified'):
            emit('email_error', {'error': 'يرجى ربط حساب Gmail أولاً'})
            return
        
        # إرسال الرد
        try:
            import smtplib
            from email.mime.text import MIMEText
            
            smtp = smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=10)
            smtp.login(creds['email'], creds['password'])
            
            # إنشاء الرسالة
            msg = MIMEText(reply_body)
            msg['Subject'] = 'Re: ' + subject
            msg['From'] = creds['email']
            msg['To'] = to_email or creds['email']
            
            smtp.send_message(msg)
            smtp.quit()
            
            emit('email_sent', {'status': 'success', 'message_id': msg_id})
            logger.info(f"Email reply sent successfully for user {user_id}")
        except Exception as smtp_err:
            logger.error(f"Error sending email: {smtp_err}")
            emit('email_error', {'error': f'فشل الإرسال: {str(smtp_err)}'})
    except Exception as e:
        logger.error(f"Error in send_email_reply: {e}")
        emit('email_error', {'error': str(e)})

@socketio.on('authorize_gmail')
def handle_authorize_gmail(data):
    """بدء عملية المصادقة مع Gmail - نسخة مبسطة"""
    try:
        user_id = data.get('user_id')
        
        # إرسال رسالة للمستخدم بطلب بيانات الدخول
        auth_message = {
            'status': 'need_credentials',
            'message': 'يرجى إدخال بيانات حسابك على Gmail',
            'instructions': 'استخدم App Password بدلاً من كلمة المرور العادية\n1. توجه إلى: https://myaccount.google.com/apppasswords\n2. اختر Gmail والجهاز\n3. انسخ الرمز المُولد'
        }
        
        emit('gmail_auth_need_creds', auth_message)
        logger.info(f"Gmail authorization initiated for user {user_id}")
    except Exception as e:
        logger.error(f"Error initiating Gmail auth: {e}")
        emit('email_error', {'error': str(e)})

@socketio.on('submit_gmail_credentials')
def handle_submit_gmail_credentials(data):
    """حفظ بيانات Gmail (البريد وكلمة المرور/App Password)"""
    print("\n" + "="*60)
    print("[GMAIL DEBUG] START - handle_submit_gmail_credentials")
    print("="*60)
    
    try:
        user_id = data.get('user_id')
        email = data.get('email')
        password = data.get('password')
        
        print(f"[GMAIL] user_id: {user_id}")
        print(f"[GMAIL] email: {email}")
        print(f"[GMAIL] password: {'*' * len(password) if password else 'None'}")
        logger.info(f"Received Gmail credentials request for user {user_id}, email: {email}")
        
        if not email or not password or not user_id:
            error_msg = 'البريد أو كلمة المرور مفقودة'
            print(f"[GMAIL] ERROR - Missing data")
            logger.warning(error_msg)
            emit('email_error', {'error': error_msg})
            return
        
        # اختبار الاتصال بـ Gmail
        print(f"[GMAIL] Testing SMTP connection...")
        logger.info(f"Verifying Gmail credentials for {email}...")
        try:
            import smtplib
            print(f"[GMAIL] Connecting to smtp.gmail.com:465...")
            with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=10) as server:
                print(f"[GMAIL] Logging in...")
                server.login(email, password)
            print(f"[GMAIL] ✅ SMTP login successful")
            logger.info(f"Gmail credentials verified successfully for {email}")
        except Exception as e:
            error_msg = f'فشل التحقق من بيانات Gmail: {str(e)}'
            print(f"[GMAIL] ❌ SMTP ERROR: {type(e).__name__}: {str(e)}")
            logger.error(f"Gmail authentication failed: {e}")
            emit('email_error', {'error': error_msg})
            print(f"[GMAIL] Emitted email_error event")
            return
        
        # حفظ البيانات في Supabase
        try:
            print(f"[GMAIL] Saving to Supabase...")
            logger.info(f"Saving Gmail credentials to Supabase for user {user_id}...")
            credentials_data = {
                'email': email,
                'password': password,
                'verified': True
            }
            
            logger.debug(f"Payload: user_id={user_id}, email={email}")
            
            response = supabase_insert('user_credentials', {
                'user_id': user_id,
                'gmail_token': credentials_data,
                'created_at': datetime.now(timezone.utc).isoformat()
            })
            
            print(f"[GMAIL] Supabase response status: {response.status_code}")
            print(f"[GMAIL] Supabase response body: {response.text[:200]}")
            logger.info(f"Insert response status: {response.status_code}")
            
            success_response = {
                'status': 'success',
                'message': f'تم الربط بنجاح مع {email}',
                'email': email
            }
            print(f"[GMAIL] ✅ Emitting gmail_auth_success event...")
            logger.info(f"Gmail credentials saved successfully for user {user_id}")
            emit('gmail_auth_success', success_response)
            print(f"[GMAIL] ✅ gmail_auth_success event emitted")
        except Exception as db_err:
            error_msg = f'فشل حفظ البيانات: {str(db_err)}'
            print(f"[GMAIL] ❌ SUPABASE ERROR: {type(db_err).__name__}: {str(db_err)}")
            logger.error(f"Failed to save Gmail credentials: {db_err}")
            logger.exception("Full traceback:")
            emit('email_error', {'error': error_msg})
            print(f"[GMAIL] Emitted email_error event")
    except Exception as e:
        error_msg = f'خطأ في عملية الربط: {str(e)}'
        print(f"[GMAIL] ❌ UNEXPECTED ERROR: {type(e).__name__}: {str(e)}")
        logger.error(f"Error submitting Gmail credentials: {e}")
        logger.exception("Full traceback:")
        emit('email_error', {'error': error_msg})
    
    print("="*60)
    print("[GMAIL DEBUG] END - handle_submit_gmail_credentials")
    print("="*60 + "\n")

@socketio.on('save_gmail_token')
def handle_save_gmail_token(data):
    """حفظ توكن Gmail للمستخدم في Supabase"""
    try:
        user_id = data.get('user_id')
        token = data.get('token')
        
        if not token or not user_id:
            emit('email_error', {'error': 'Missing user_id or token'})
            return
        
        # حفظ التوكن في Supabase
        supabase_insert('user_credentials', {
            'user_id': user_id,
            'gmail_token': token,
            'created_at': datetime.now(timezone.utc).isoformat()
        })
        
        emit('gmail_auth_success', {'status': 'Gmail authorized successfully'})
        logger.info(f"Gmail token saved for user {user_id}")
    except Exception as e:
        logger.error(f"Error saving Gmail token: {e}")
        emit('email_error', {'error': str(e)})

@socketio.on('disconnect')
def handle_disconnect():
    """تحديث حالة الأجهزة عند قطع الاتصال"""
    try:
        # تحديث حالة الجهاز المرتبط بهذا الـ SID في Supabase (اختياري، يمكن الاعتماد على last_seen)
        supabase_patch('devices', {'socket_id': f'eq.{request.sid}'}, {"status": "offline"})
        logger.info(f"Connection closed for SID: {request.sid}")
    except:
        pass

@socketio.on('device_heartbeat')
def handle_device_heartbeat(data):
    """استلام نبض دوري من الجهاز لتحديث حالته"""
    try:
        device_id = data.get('device_id')
        status = data.get('status', 'online')
        memory_free_mb = data.get('memory_free_mb')

        if not device_id:
            return
        
        # تحديث حالة الجهاز
        update_payload = {
            'status': status,
            'last_seen': datetime.now(timezone.utc).isoformat()
        }
        
        if memory_free_mb is not None:
            update_payload['memory_free_mb'] = memory_free_mb
        
        supabase_patch('devices', {'id': f'eq.{device_id}'}, update_payload)
        logger.debug(f"Heartbeat received from device {device_id}: status={status}")
    except Exception as e:
        logger.error(f"Error handling heartbeat: {e}")

if __name__ == '__main__':
    # استخدام eventlet للإنتاجية العالية في WebSockets
    socketio.run(app, host='0.0.0.0', port=5050, debug=False, allow_unsafe_werkzeug=True)
