import os
import re
import json
import math
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlparse
from flask import Flask, request, jsonify
from flask_cors import CORS
import requests

# ==========================================
# 1. CẤU HÌNH BIẾN MÔI TRƯỜNG & KHỞI TẠO
# ==========================================
SUPABASE_URL = os.environ.get('SUPABASE_URL', '').strip()
SUPABASE_KEY = os.environ.get('SUPABASE_KEY', '').strip()

SHOPEE_AFFILIATE_ID = os.environ.get('SHOPEE_AFFILIATE_ID', '17317720169').strip()
RIOHUB_API_KEY = os.environ.get('RIOHUB_API_KEY', '').strip()
SHOPEE_API_KEY = os.environ.get('SHOPEE_API_KEY', '99ba514854ed2fdf9b68b6a913aa8192a1021272ee82f639').strip()

CASHBACK_RATE = float(os.environ.get('CASHBACK_PERCENT', 60)) / 100.0
CREATOR_USERNAME = os.environ.get('CREATOR_USERNAME', 'thaonguyen2002').strip()

RIOHUB_BASE_URLS = [
    "https://riohub.vn/api/v1",
    "https://riohub.riokupon.com/api/v1",
    "https://riohub.riokupon.me/api/v1"
]

app = Flask(__name__)
CORS(app)

# ==========================================
# 2. KẾT NỐI CƠ SỞ DỮ LIỆU SUPABASE
# ==========================================
supabase = None
if SUPABASE_URL and SUPABASE_KEY:
    try:
        from supabase import create_client
        supabase = create_client(SUPABASE_URL.strip("[]'\" "), SUPABASE_KEY.strip("[]'\" "))
        print("✅ Kết nối Supabase thành công!")
    except Exception as e:
        print(f"❌ Lỗi khởi tạo Supabase: {e}")

def log_click(user_id, raw_url):
    if not supabase: return
    try:
        supabase.table('clicks').insert({
            "user_id": str(user_id),
            "original_url": raw_url,
            "created_at": datetime.now().isoformat()
        }).execute()
    except Exception:
        pass

# ==========================================
# 3. HÀM XỬ LÝ CHUYỂN ĐỔI LINK TIKTOK (RIOHUB)
# ==========================================
def validate_and_clean_sub_id(user_id: str) -> str:
    clean_id = re.sub(r'[^A-Za-z0-9_.-]', '_', str(user_id))
    if not clean_id:
        clean_id = "web_user"
    return clean_id[:128]

def createAffiliateLink(product_url_or_id: str, user_id: str):
    sub_id_str = validate_and_clean_sub_id(user_id)

    if not RIOHUB_API_KEY:
        return None, "Hệ thống chưa cài đặt RIOHUB_API_KEY!"

    target_url = product_url_or_id
    if str(target_url).startswith("http"):
        try:
            r_head = requests.head(target_url, allow_redirects=True, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
            target_url = r_head.url
        except Exception:
            pass

    endpoint = "/partner/tiktok/affiliate/links"
    payload = {
        "creator_username": CREATOR_USERNAME,
        "sub_id": sub_id_str
    }
    
    if str(target_url).startswith("http"):
        payload["product_url"] = target_url
    else:
        payload["product_id"] = str(target_url)

    headers = {
        "X-Riohub-Api-Key": RIOHUB_API_KEY,
        "Content-Type": "application/json"
    }

    for base_url in RIOHUB_BASE_URLS:
        url = base_url + endpoint
        for attempt in range(3):
            try:
                res = requests.post(url, json=payload, headers=headers, timeout=10)
                if res.status_code == 429:
                    retry_after = int(res.headers.get("Retry-After", 2))
                    time.sleep(retry_after)
                    continue

                if res.status_code == 422:
                    try:
                        err_data = res.json()
                        err_code = err_data.get("error", {}).get("code", "")
                        msg = err_data.get("message", "Tham số không hợp lệ")
                    except:
                        err_code, msg = "", res.text
                    if err_code == "product_not_promotable" or "product_not_promotable" in res.text:
                        return None, "Sản phẩm này hiện không có hoa hồng hoặc bị TikTok hạn chế!"
                    return None, f"Lỗi 422: {msg}"

                if res.status_code in [401, 403, 404]:
                    return None, f"Lỗi xác thực RioHub ({res.status_code})."

                if res.status_code >= 500:
                    return None, f"Lỗi máy chủ RioHub ({res.status_code})."

                if res.status_code == 200:
                    data = res.json()
                    aff_link = data.get("affiliate_link")
                    if aff_link:
                        return aff_link, None
                    return None, "API trả về thành công nhưng thiếu link."

            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.SSLError):
                break 
            except Exception:
                return None, "Đã có lỗi xảy ra khi kết nối tới RioHub!"

    return None, "Không thể kết nối tới máy chủ RioHub!"

# ==========================================
# 4. HÀM XỬ LÝ CHUYỂN ĐỔI LINK SHOPEE (AN_REDIR CHUẨN)
# ==========================================
def clean_shopee_url(raw_url: str) -> str:
    target_url = raw_url.strip()
    if any(domain in target_url.lower() for domain in ["s.shopee.vn", "shp.ee", "shope.ee"]):
        try:
            r = requests.head(target_url, allow_redirects=True, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
            target_url = r.url
        except Exception:
            try:
                r = requests.get(target_url, allow_redirects=True, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
                target_url = r.url
            except Exception:
                pass

    parsed = urlparse(target_url)
    netloc = parsed.netloc if parsed.netloc else "shopee.vn"
    clean_url = f"https://{netloc}{parsed.path}"
    return clean_url

def convert_shopee_link(original_url: str, user_id: str) -> str:
    try:
        if not SHOPEE_AFFILIATE_ID:
            print("❌ Thiếu SHOPEE_AFFILIATE_ID!")
            return None

        clean_landing_page = clean_shopee_url(original_url)
        encoded_landing = quote(clean_landing_page, safe='')
        formatted_sub_id = validate_and_clean_sub_id(user_id)
        
        affiliate_link = (
            f"https://s.shopee.vn/an_redir"
            f"?origin_link={encoded_landing}"
            f"&affiliate_id={SHOPEE_AFFILIATE_ID}"
            f"&sub_id={formatted_sub_id}"
        )
        return affiliate_link
    except Exception as e:
        print(f"❌ Lỗi tạo link Shopee an_redir: {e}")
        return None

# ==========================================
# 4.1 HÀM ĐỒNG BỘ ĐƠN HÀNG SHOPEE TỪ ADDLIVETAG
# ==========================================
def sync_shopee_orders():
    if not supabase or not SHOPEE_API_KEY:
        return
    try:
        today = datetime.now().strftime('%Y-%m-%d')
        past_date = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        
        url = f"https://addlivetag.com/api/v1/conversions.php?api_key={SHOPEE_API_KEY}&type=items&from={past_date}&to={today}"
        res = requests.get(url, timeout=10)
        if res.status_code == 200:
            data = res.json()
            orders = data.get('data', []) or data.get('items', []) or []
            for item in orders:
                order_id = str(item.get('order_id') or item.get('order_sn', '')).strip()
                sub_id = str(item.get('sub_id', '')).strip()
                commission_goc = float(item.get('commission') or item.get('estimated_commission', 0))
                status = str(item.get('status', 'pending')).strip()

                if order_id and sub_id:
                    thuc_nhan = commission_goc * CASHBACK_RATE
                    supabase.table('transactions').upsert({
                        "order_id": order_id,
                        "user_id": sub_id,
                        "commission_goc": commission_goc,
                        "thuc_nhan": thuc_nhan,
                        "status": status,
                        "updated_at": datetime.now().isoformat()
                    }, on_conflict="order_id").execute()
    except Exception as e:
        print(f"Lỗi đồng bộ Shopee: {e}")

# ==========================================
# 4.2 HÀM LẤY THÔNG TIN SẢN PHẨM SHOPEE
# ==========================================
def get_shopee_product_info(original_url: str):
    if not SHOPEE_API_KEY:
        return {"title": "Sản phẩm Shopee", "image": "", "price": 0, "commission_rate": 5}
    try:
        api_url = f"https://addlivetag.com/api/v1/product.php?api_key={SHOPEE_API_KEY}&url={quote(original_url)}"
        res = requests.get(api_url, timeout=5)
        if res.status_code == 200:
            data = res.json()
            return {
                "title": data.get("title") or data.get("name", "Sản phẩm Shopee"),
                "image": data.get("image") or data.get("thumbnail", ""),
                "price": float(data.get("price", 0)),
                "commission_rate": float(data.get("commission_rate", 5))
            }
    except Exception as e:
        print(f"Lỗi lấy thông tin sản phẩm: {e}")
    
    return {
        "title": "Sản phẩm mua sắm qua Shopee Affiliate",
        "image": "",
        "price": 0,
        "commission_rate": 5
    }

# ==========================================
# 5. API CHÍNH CHO WEBSITE (DÁN LINK TRỰC TIẾP)
# ==========================================
@app.route('/api/convert', methods=['POST'])
def web_convert_link():
    try:
        data = request.get_json(silent=True) or {}
        raw_url = data.get('url', '').strip()
        user_id = data.get('user_id', 'web_user').strip()

        if not raw_url:
            return jsonify({"success": False, "error": "Vui lòng nhập đường dẫn sản phẩm!"}), 400

        log_click(user_id, raw_url)
        
        afflink = None
        platform = ""
        prod_info = {"title": "Sản phẩm Affiliate", "image": "", "price": 0}
        cashback_amount = 0

        if "tiktok" in raw_url.lower():
            platform = "TikTok Shop"
            afflink, err_msg = createAffiliateLink(raw_url, user_id)
            if not afflink:
                return jsonify({"success": False, "error": f"Lỗi TikTok: {err_msg or 'Không thể tạo link qua RioHub.'}"}), 400

        elif any(d in raw_url.lower() for d in ["shopee", "shp.ee", "shope.ee"]):
            platform = "Shopee"
            afflink = convert_shopee_link(raw_url, user_id)
            if not afflink:
                return jsonify({"success": False, "error": "Lỗi Shopee: Không thể khởi tạo link mua hàng."}), 400
            
            prod_info = get_shopee_product_info(raw_url)
            estimated_commission = (prod_info["price"] * prod_info["commission_rate"] / 100) if prod_info["price"] > 0 else 5000
            cashback_amount = int(estimated_commission * CASHBACK_RATE)
        else:
            return jsonify({"success": False, "error": "Hệ thống chỉ hỗ trợ tạo link cho Shopee và TikTok Shop!"}), 400

        return jsonify({
            "success": True,
            "platform": platform,
            "affiliate_link": afflink,
            "product_title": prod_info["title"],
            "product_image": prod_info["image"],
            "product_price": prod_info["price"],
            "cashback_preview": cashback_amount
        })

    except Exception as e:
        return jsonify({"success": False, "error": f"Lỗi hệ thống: {str(e)}"}), 500

# ==========================================
# 6. API NHẬN WEBHOOK / POSTBACK TỪ RIOHUB (BẢN CHUẨN ĐẦY ĐỦ TỪ CODER)
# ==========================================
def _riohub_first(data, *keys):
    for key in keys:
        value = data.get(key)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            return value
    return None

def _riohub_identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    return str(value).strip() or None

def _rio_db_error(error, data):
    private = []
    def collect(value):
        if isinstance(value, dict):
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)
        elif value is not None:
            private.append(str(value))
    collect(data)
    private.extend(value for key, value in os.environ.items() if any(word in key.upper() for word in ('KEY', 'TOKEN', 'SECRET', 'PASSWORD')))
    message = str(error)
    for value in sorted(set(private), key=len, reverse=True):
        if value:
            message = message.replace(value, '[REDACTED]')
    message = re.sub(r'(?:sb_secret_|sb_publishable_)[A-Za-z0-9_.-]+', '[REDACTED]', message)
    message = re.sub(r'ey[J-Z][A-Za-z0-9_.-]+\.[A-Za-z0-9_.-]+\.[A-Za-z0-9_.-]+', '[REDACTED]', message)
    return json.dumps(message, ensure_ascii=True)

def _riohub_unwrap(envelope):
    inner = envelope.get('data')
    if isinstance(inner, str):
        try:
            inner = json.loads(inner)
        except ValueError:
            inner = None
    if not isinstance(inner, dict):
        return envelope
    for key in ('order', 'conversion', 'transaction'):
        if isinstance(inner.get(key), dict):
            inner = dict(inner[key])
    print('RIOHUB data keys=' + json.dumps(sorted(inner.keys()), ensure_ascii=True), flush=True)
    merged = {key: value for key, value in envelope.items() if key != 'data'}
    merged.update(inner)
    return merged

@app.route('/api/riohub-webhook', methods=['GET', 'POST'])
def riohub_webhook():
    print('RIOHUB hit method=' + request.method + ' content_type=' + json.dumps(request.content_type, ensure_ascii=True) + ' query_keys=' + json.dumps(sorted(request.args.keys()), ensure_ascii=True), flush=True)
    body = request.get_json(silent=True)
    if body is None and request.form:
        body = request.form.to_dict()
    if body is None and request.method == 'GET':
        body = request.args.to_dict()
    if body is None:
        body = {}
    if not isinstance(body, dict):
        print('RIOHUB payload keys[]: invalid payload object', flush=True)
        return jsonify(ok=False, reason='invalid_payload'), 200

    print('RIOHUB payload keys=' + json.dumps(sorted(body.keys()), ensure_ascii=True), flush=True)
    data = _riohub_unwrap(body)

    order_id = _riohub_identifier(_riohub_first(data, 'order_id', 'order_sn', 'id'))
    if order_id is None:
        print('RIOHUB warning: missing_order_id', flush=True)
        return jsonify(ok=False, reason='missing_order_id'), 200

    sub_id = _riohub_identifier(_riohub_first(data, 'subid', 'sub1', 'sub_id', 'tag', 'user_sub_id', 'customer_id'))
    if sub_id is None:
        print('RIOHUB warning: missing_sub_id', flush=True)
        return jsonify(ok=False, reason='missing_sub_id'), 200
    raw_comm = _riohub_first(data, 'actual_commission', 'commission', 'est_commission', 'earned_commission')
    try:
        if isinstance(raw_comm, bool):
            raise ValueError('boolean commission')
        commission_goc = float(raw_comm) if raw_comm is not None else 0.0
        if not math.isfinite(commission_goc):
            raise ValueError('nonfinite commission')
    except (TypeError, ValueError, OverflowError):
        commission_goc = 0.0
        print('RIOHUB warning: missing_or_invalid_commission', flush=True)

    status = _riohub_identifier(_riohub_first(data, 'status', 'order_status'))
    thuc_nhan = commission_goc * CASHBACK_RATE if commission_goc is not None else None
    if thuc_nhan is not None and not math.isfinite(thuc_nhan):
        print('RIOHUB error: invalid cashback calculation', flush=True)
        return jsonify(ok=False, reason='invalid_cashback'), 500
def _normalize_webhook_status(raw_status, event_name='', raw_text=''):
    s = str(raw_status if raw_status is not None else '').strip().lower()
    ev = str(event_name or '').strip().lower()
    txt = str(raw_text or '').strip().lower()
    combined = f"{s} {ev} {txt}".strip()

    if s == '3' or any(k in combined for k in (
        'cancel', 'canceled', 'refund', 'refunded', 'return', 'returned',
        'reject', 'rejected', 'invalid', 'fail', 'failed', 'bom', 'huy', 'hoan'
    )):
        return '3'
    if s == '2' or any(k in combined for k in (
        'completed', 'settled', 'approved', 'paid', 'success', 'done'
    )):
        return '2'
    return '1'


@app.route('/api/riohub-webhook', methods=['GET', 'POST'])
def riohub_webhook():
    print('RIOHUB hit method=' + request.method + ' content_type=' + json.dumps(request.content_type, ensure_ascii=True) + ' query_keys=' + json.dumps(sorted(request.args.keys()), ensure_ascii=True), flush=True)
    body = request.get_json(silent=True)
    if body is None and request.form:
        body = request.form.to_dict()
    if body is None and request.method == 'GET':
        body = request.args.to_dict()
    if body is None:
        body = {}
    if not isinstance(body, dict):
        print('RIOHUB payload keys[]: invalid payload object', flush=True)
        return jsonify(ok=False, reason='invalid_payload'), 200

    print('RIOHUB payload keys=' + json.dumps(sorted(body.keys()), ensure_ascii=True), flush=True)
    data = _riohub_unwrap(body)

    order_id = _riohub_identifier(_riohub_first(data, 'order_id', 'order_sn', 'id'))
    if order_id is None:
        print('RIOHUB warning: missing_order_id', flush=True)
        return jsonify(ok=False, reason='missing_order_id'), 200

    sub_id = _riohub_identifier(_riohub_first(data, 'subid', 'sub1', 'sub_id', 'tag', 'user_sub_id', 'customer_id'))
    if sub_id is None:
        print('RIOHUB warning: missing_sub_id', flush=True)
        return jsonify(ok=False, reason='missing_sub_id'), 200

    raw_comm = _riohub_first(data, 'actual_commission', 'commission', 'est_commission', 'earned_commission')
    try:
        if isinstance(raw_comm, bool):
            raise ValueError('boolean commission')
        commission_goc = float(raw_comm) if raw_comm is not None else 0.0
        if not math.isfinite(commission_goc):
            raise ValueError('nonfinite commission')
    except (TypeError, ValueError, OverflowError):
        commission_goc = 0.0
        print('RIOHUB warning: missing_or_invalid_commission', flush=True)

    event_name = str(_riohub_first(data, 'event') or body.get('event') or '').strip().lower()
    platform_name = str(_riohub_first(data, 'platform') or '').strip().lower()
    raw_status = _riohub_first(data, 'status', 'order_status')
    raw_status_text = str(_riohub_first(data, 'order_status_raw', 'status_text') or '').strip().lower()

    is_shopee = event_name.startswith('shopee.') or platform_name == 'shopee'
    raw_status_str = str(raw_status if raw_status is not None else '').strip().lower()

    if is_shopee or raw_status_str in {
        '1', '2', '3', 'pending', 'completed', 'settled', 'approved', 'paid',
        'cancelled', 'canceled', 'refunded', 'rejected', 'invalid', 'failed'
    }:
        status = _normalize_webhook_status(raw_status, event_name, raw_status_text)
    else:
        status = _riohub_identifier(raw_status)

    thuc_nhan = 0.0 if status == '3' else (commission_goc * CASHBACK_RATE if commission_goc is not None else None)
    if thuc_nhan is not None and not math.isfinite(thuc_nhan):
        print('RIOHUB error: invalid cashback calculation', flush=True)
        return jsonify(ok=False, reason='invalid_cashback'), 500

    try:
        if supabase is None:
            raise RuntimeError('Supabase client unavailable')
        row = {
            'order_id': order_id,
            'user_id': sub_id,
            'commission_goc': commission_goc,
            'thuc_nhan': thuc_nhan,
            'status': status,
            'updated_at': datetime.now().isoformat()
        }
        row = {key: value for key, value in row.items() if value is not None}
        supabase.table('transactions').upsert(row, on_conflict='order_id').execute()
    except Exception as db_err:
        print('RIOHUB database error:', _rio_db_error(db_err, data), flush=True)
        return jsonify(ok=False, reason='database_error'), 500

    print('RIOHUB success: order_id=' + json.dumps(order_id, ensure_ascii=True) + ' status=' + json.dumps(status, ensure_ascii=True), flush=True)
    return jsonify(ok=True), 200

    try:
        if supabase is None:
            raise RuntimeError('Supabase client unavailable')
        row = {
            'order_id': order_id,
            'user_id': sub_id,
            'commission_goc': commission_goc,
            'thuc_nhan': thuc_nhan,
            'status': status,
            'updated_at': datetime.now().isoformat()
        }
        row = {key: value for key, value in row.items() if value is not None}
        supabase.table('transactions').upsert(row, on_conflict='order_id').execute()
    except Exception as db_err:
        print('RIOHUB database error:', _rio_db_error(db_err, data), flush=True)
        return jsonify(ok=False, reason='database_error'), 500

    print('RIOHUB success: order_id=' + json.dumps(order_id, ensure_ascii=True), flush=True)
    return jsonify(ok=True), 200

# ==========================================
# 6.1 API KÍCH HOẠT QUÉT ĐƠN SHOPEE THỦ CÔNG
# ==========================================
@app.route('/api/sync-shopee', methods=['GET', 'POST'])
def trigger_sync_shopee():
    try:
        sync_shopee_orders()
        return jsonify({"success": True, "message": "Đã quét và đồng bộ đơn hàng Shopee thành công!"}), 200
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
# ==========================================
# 6.2 API NHẬN WEBHOOK / POSTBACK ĐƠN SHOPEE (THEO CẤU TRÚC EVENT + DATA)
# ==========================================
def _parse_shopee_webhook_status(data_obj, event_name=''):
    raw = str(data_obj.get('status') if data_obj.get('status') is not None else '').strip().lower()
    raw_text = str(data_obj.get('order_status_raw') or event_name or '').strip().lower()

    if raw == '2' or any(k in raw_text for k in ('settled', 'completed', 'approved', 'paid', 'success')):
        return '2'
    if raw == '3' or any(k in raw_text for k in ('cancel', 'refund', 'reject', 'invalid')):
        return '3'
    return '1'

@app.route('/api/shopee-webhook', methods=['GET', 'POST'])
def shopee_webhook():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = request.form.to_dict() if request.form else (request.args.to_dict() if request.args else {})
    if not isinstance(body, dict):
        return jsonify(ok=False, reason='invalid_payload'), 200

    event_name = str(body.get('event') or '').strip()
    data_obj = body.get('data') if isinstance(body.get('data'), dict) else body

    order_id = str(data_obj.get('order_id') or data_obj.get('order_sn') or '').strip()
    if not order_id:
        return jsonify(ok=False, reason='missing_order_id'), 200

    sub_id = str(
        data_obj.get('subid')
        or data_obj.get('sub_id')
        or data_obj.get('sub1')
        or 'web_user'
    ).strip()

    raw_comm = (
        data_obj.get('actual_commission')
        if data_obj.get('actual_commission') is not None
        else (data_obj.get('est_commission') if data_obj.get('est_commission') is not None else data_obj.get('gross_commission'))
    )
    try:
        commission_goc = float(raw_comm) if raw_comm is not None else 0.0
    except (TypeError, ValueError):
        commission_goc = 0.0

    status = _parse_shopee_webhook_status(data_obj, event_name)
    thuc_nhan = commission_goc * CASHBACK_RATE

    if supabase is None:
        return jsonify(ok=False, reason='db_unavailable'), 503

    row = {
        'order_id': order_id,
        'user_id': validate_and_clean_sub_id(sub_id),
        'commission_goc': commission_goc,
        'thuc_nhan': thuc_nhan,
        'status': status,
        'updated_at': datetime.now().isoformat()
    }
    supabase.table('transactions').upsert(row, on_conflict='order_id').execute()
    return jsonify(ok=True, order_id=order_id, status=status), 200
    
# ==========================================
# PHẦN B: ĐOẠN API TÀI KHOẢN VÀ RÚT TIỀN MỚI TỪ FILE `buoc2-render-api.docx`
# ==========================================
import hmac
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from functools import wraps

def joli_api_guard(handler):
    @wraps(handler)
    def guarded(*args, **kwargs):
        expected = os.environ.get('ACCOUNT_API_SECRET', '')
        supplied = request.headers.get('X-Account-Secret', '')
        if not expected or not hmac.compare_digest(expected.encode(), supplied.encode()):
            return jsonify(ok=False), 401
        if supabase is None:
            return jsonify(ok=False), 503
        try:
            return handler(*args, **kwargs)
        except Exception:
            return jsonify(ok=False), 503
    return guarded

def joli_decimal(value):
    number = Decimal(str(value if value is not None else 0))
    if not number.is_finite():
        raise ValueError('Invalid database amount')
    return number

def joli_user_id(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    return validate_and_clean_sub_id(raw)

def joli_rows(table, user_id=None):
    offset = 0
    while True:
        query = supabase.table(table).select('*')
        if user_id is not None:
            query = query.eq('user_id', user_id)
        if table == 'transactions':
            query = query.order('updated_at', desc=True).order('order_id')
        else:
            query = query.order('created_at', desc=True).order('id', desc=True)
        rows = query.range(offset, offset + 49).execute().data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('Invalid database response')
        yield from rows
        if len(rows) < 50:
            break
        offset += 50

def joli_totals(transactions, withdrawals):
    pending = Decimal(0)
    approved = Decimal(0)
    settled = Decimal(0)
    reserved = Decimal(0)
    withdrawn = Decimal(0)
    approved_statuses = {'2', 'completed', 'approved', 'settled', 'paid'}
    excluded = {'cancelled', 'refunded', 'rejected', 'invalid'}
    for row in transactions:
        amount = joli_decimal(row.get('thuc_nhan'))
        status = str(row.get('status') or '').strip().lower()
        if status in approved_statuses:
            approved += amount
        elif status not in excluded:
            pending += amount
        if str(row.get('status')) == '2':
            settled += amount
    for row in withdrawals:
        amount = joli_decimal(row['amount'])
        w_status = str(row.get('status') or '').strip().lower()
        
        # Chỉ giữ lại (reserved) khi đang chờ duyệt hoặc đã duyệt nhưng chưa trả tiền
        if w_status in {'pending', 'approved'}:
            reserved += amount
            
        # Nếu đã thanh toán (paid), tính vào tổng tiền đã rút
        if w_status == 'paid':
            withdrawn += amount
            
        # Nếu đã thanh toán (paid), đưa phần Đã quyết toán về 0
    approved_display = Decimal(0) if withdrawn > 0 else approved

    # Trừ đi số tiền đã thanh toán (paid) khỏi số dư có thể rút
    available = settled - reserved - withdrawn
    if available < 0:
        available = Decimal(0)

    return dict(
        balance_pending=float(pending),
        balance_approved=float(approved_display),
        balance_available=float(available),
        balance_withdrawn=float(withdrawn),
        total_orders=len(transactions),
        has_pending=any(str(row.get('status')) == 'pending' for row in withdrawals),
    )
def joli_order(row):
    return dict(
        order_id=row.get('order_id'), status=row.get('status'),
        commission_goc=float(joli_decimal(row.get('commission_goc'))),
        thuc_nhan=float(joli_decimal(row.get('thuc_nhan'))), updated_at=row.get('updated_at'),
    )
def joli_rpc(name, parameters, success_code=200):
    data = supabase.rpc(name, parameters).execute().data
    if not isinstance(data, dict) or not isinstance(data.get('ok'), bool):
        raise ValueError('Invalid database response')
    if data['ok']:
        if not isinstance(data.get('withdrawal'), dict):
            raise ValueError('Missing withdrawal')
        return jsonify(data), success_code
    code = data.get('code')
    reasons = {'invalid_amount', 'insufficient_balance', 'pending_exists',
               'invalid_status', 'not_found', 'final_status'}
    if code not in {400, 404, 409} or data.get('reason') not in reasons:
        raise ValueError('Invalid database error')
    return jsonify(ok=False, reason=data['reason']), code
@app.route('/api/account-summary', methods=['GET'])
@joli_api_guard
def joli_account_summary():
    user_id = joli_user_id(request.args.get('user_id'))
    if user_id is None:
        return jsonify(ok=False), 400
    transactions = list(joli_rows('transactions', user_id))
    withdrawals = list(joli_rows('withdraw_requests', user_id))
    totals = joli_totals(transactions, withdrawals)
    return jsonify(
        ok=True, user_id=user_id, **totals,
        orders=[joli_order(row) for row in transactions[:50]], withdrawals=withdrawals[:20],
    )
@app.route('/api/withdraw-request', methods=['POST'])
@joli_api_guard
def joli_withdraw_request():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ok=False, reason='invalid_body'), 400
    user_id = joli_user_id(body.get('user_id'))
    if user_id is None:
        return jsonify(ok=False, reason='invalid_user_id'), 400
    raw = body.get('amount')
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return jsonify(ok=False, reason='invalid_amount'), 400
    try:
        amount = Decimal(str(raw))
    except InvalidOperation:
        return jsonify(ok=False, reason='invalid_amount'), 400
    if not amount.is_finite() or amount < 30000 or amount != amount.to_integral_value():
        return jsonify(ok=False, reason='invalid_amount'), 400
    # PostgreSQL serializes balance checking and insertion across all Render workers.
    if amount > Decimal('9007199254740991'):
        return jsonify(ok=False, reason='invalid_amount'), 400
    return joli_rpc('joli_create_withdrawal', {
        'p_user_id': user_id, 'p_amount': int(amount),
    }, 201)
    from datetime import timezone

def joli_reward_referrer_on_first_paid(referred_user_id):
    if supabase is None:
        return
    clean_referred = str(referred_user_id or '').strip()
    if not clean_referred:
        return

    # 1. Tìm bản ghi giới thiệu đang chờ (pending) của người được giới thiệu
    ref_res = (
        supabase.table('referrals')
        .select('id, referrer_id, reward_amount, status')
        .eq('referred_id', clean_referred)
        .eq('status', 'pending')
        .limit(1)
        .execute()
    )
    ref_rows = ref_res.data or []
    if not ref_rows:
        return
    ref_row = ref_rows[0]

    # 2. Chỉ tính khi đây là lần rút tiền 'paid' đầu tiên của người được giới thiệu
    paid_res = (
        supabase.table('withdraw_requests')
        .select('id')
        .eq('user_id', clean_referred)
        .eq('status', 'paid')
        .execute()
    )
    paid_rows = paid_res.data or []
    if len(paid_rows) != 1:
        return

    referrer_id = str(ref_row.get('referrer_id') or '').strip()
    reward_amount = float(ref_row.get('reward_amount') or 30000)
    if not referrer_id or reward_amount <= 0:
        return

    # 3. Cộng 30.000đ vào transactions cho người giới thiệu (tránh trùng bằng order_id REF_...)
    bonus_order_id = f"REF_{clean_referred}"
    existed_res = (
        supabase.table('transactions')
        .select('order_id')
        .eq('order_id', bonus_order_id)
        .limit(1)
        .execute()
    )
    if not (existed_res.data or []):
        supabase.table('transactions').insert({
            'order_id': bonus_order_id,
            'user_id': referrer_id,
            'commission_goc': reward_amount,
            'thuc_nhan': reward_amount,
            'status': '2',
            'updated_at': datetime.now().isoformat(),
        }).execute()

    # 4. Đánh dấu đã trả thưởng trên bảng referrals
    supabase.table('referrals').update({
        'status': 'rewarded',
        'rewarded_at': datetime.now().isoformat(),
    }).eq('id', ref_row['id']).execute()


@app.route('/api/referral/bind', methods=['POST'])
@joli_api_guard
def joli_referral_bind():
    body = request.get_json(silent=True) or {}
    referrer_id = joli_user_id(body.get('referrer_id'))
    referred_id = joli_user_id(body.get('referred_id'))

    if not referrer_id or not referred_id or referrer_id == referred_id:
        return jsonify(ok=False, reason='invalid_referral'), 400

    existing_res = (
        supabase.table('referrals')
        .select('id, status')
        .eq('referred_id', referred_id)
        .limit(1)
        .execute()
    )
    if existing_res.data:
        return jsonify(ok=True, already_bound=True), 200

    supabase.table('referrals').insert({
        'referrer_id': referrer_id,
        'referred_id': referred_id,
        'reward_amount': 30000,
        'status': 'pending',
    }).execute()
    return jsonify(ok=True, bound=True), 201
@app.route('/api/referral/click', methods=['POST'])
@joli_api_guard
def joli_referral_click():
    try:
        body = request.get_json(silent=True) or {}
        referrer_id = str(body.get('referrer_id') or '').strip()
        if not referrer_id:
            return jsonify(ok=False, reason='missing_referrer_id'), 400

        supabase.table('referral_clicks').insert({
            'referrer_id': referrer_id,
        }).execute()

        return jsonify(ok=True)
    except Exception as exc:
        print('joli_referral_click error:', repr(exc), flush=True)
        return jsonify(ok=False, reason='server_error'), 503


@app.route('/api/referral/stats', methods=['GET'])
@joli_api_guard
def joli_referral_stats():
    try:
        user_id = str(request.args.get('user_id') or '').strip()
        if not user_id:
            return jsonify(ok=False, reason='missing_user_id'), 400

        click_rows = (
            supabase.table('referral_clicks')
            .select('id')
            .eq('referrer_id', user_id)
            .execute()
            .data
            or []
        )
        clicks_count = len(click_rows)

        ref_rows = (
            supabase.table('referrals')
            .select('referred_id, status')
            .eq('referrer_id', user_id)
            .execute()
            .data
            or []
        )
        registered_count = len(ref_rows)
        rewarded_count = sum(
            1 for r in ref_rows if str(r.get('status') or '').strip().lower() == 'rewarded'
        )

        return jsonify(
            ok=True,
            user_id=user_id,
            clicks=clicks_count,
            registered=registered_count,
            rewarded=rewarded_count,
        )
    except Exception as exc:
        print('joli_referral_stats error:', repr(exc), flush=True)
        return jsonify(ok=False, reason='server_error'), 503
        
def joli_month_key(row):
    vn_tz = timezone(timedelta(hours=7))
    raw = row.get('updated_at') or row.get('created_at')
    if not raw:
        return 'Khác'
    try:
        s = str(raw).strip()
        if s.endswith('Z'):
            s = s[:-1] + '+00:00'
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(vn_tz).strftime('%Y-%m')
    except Exception:
        s = str(raw)
        return s[:7] if len(s) >= 7 else 'Khác'


def joli_monthly_stats(all_transactions):
    buckets = {}
    for row in all_transactions:
        m = joli_month_key(row)
        if m not in buckets:
            buckets[m] = {
                'month': m,
                'settled_count': 0,
                'settled_commission_goc': Decimal(0),
                'settled_thuc_nhan': Decimal(0),
                'gross_profit': Decimal(0),
                'pending_count': 0,
                'pending_commission_goc': Decimal(0),
                'pending_thuc_nhan': Decimal(0),
                'cancelled_count': 0,
                'cancelled_commission_goc': Decimal(0),
                'cancelled_thuc_nhan': Decimal(0),
            }
        st = str(row.get('status') or '').strip().lower()
        goc = joli_decimal(row.get('commission_goc'))
        nhan = joli_decimal(row.get('thuc_nhan'))
        b = buckets[m]

        if st == '2':
            b['settled_count'] += 1
            b['settled_commission_goc'] += goc
            b['settled_thuc_nhan'] += nhan
            b['gross_profit'] += (goc - nhan)
        elif st == '1':
            b['pending_count'] += 1
            b['pending_commission_goc'] += goc
            b['pending_thuc_nhan'] += nhan
        elif st in {'3', 'cancelled', 'canceled', 'rejected', 'invalid'}:
            b['cancelled_count'] += 1
            b['cancelled_commission_goc'] += goc
            b['cancelled_thuc_nhan'] += nhan

    result = []
    for m in sorted(buckets.keys(), reverse=True):
        b = buckets[m]
        result.append({
            'month': b['month'],
            'settled_count': b['settled_count'],
            'settled_commission_goc': float(b['settled_commission_goc']),
            'settled_thuc_nhan': float(b['settled_thuc_nhan']),
            'gross_profit': float(b['gross_profit']),
            'pending_count': b['pending_count'],
            'pending_commission_goc': float(b['pending_commission_goc']),
            'pending_thuc_nhan': float(b['pending_thuc_nhan']),
            'cancelled_count': b['cancelled_count'],
            'cancelled_commission_goc': float(b['cancelled_commission_goc']),
            'cancelled_thuc_nhan': float(b['cancelled_thuc_nhan']),
        })
    return result
@app.route('/api/admin/overview', methods=['GET'])
@joli_api_guard
def joli_admin_overview():
    try:
        all_transactions = list(joli_rows('transactions'))
        withdrawals = list(joli_rows('withdraw_requests'))
        tx_by_user = defaultdict(list)
        wd_by_user = defaultdict(list)
        for row in all_transactions:
            uid = row.get('user_id')
            if uid is not None:
                tx_by_user[str(uid)].append(row)
        for row in withdrawals:
            uid = row.get('user_id')
            if uid is not None:
                wd_by_user[str(uid)].append(row)
        all_uids = sorted(set(tx_by_user.keys()) | set(wd_by_user.keys()))
        users = []
        for uid in all_uids:
            t_info = joli_totals(tx_by_user.get(uid, []), wd_by_user.get(uid, []))
            users.append({
                'user_id': uid,
                'balance_pending': t_info['balance_pending'],
                'balance_approved': t_info['balance_approved'],
                'balance_withdrawn': t_info['balance_withdrawn'],
                'balance_available': t_info['balance_available'],
                'total_orders': t_info['total_orders'],
            })
        monthly_stats = joli_monthly_stats(all_transactions)
        return jsonify(
            ok=True,
            users=users,
            withdrawals=withdrawals[:200],
            monthly_stats=monthly_stats,
        )
    except Exception as exc:                                                                      
        print('joli_admin_overview error:', repr(exc), flush=True)
        return jsonify(ok=False, reason='server_error'), 503                   
@app.route('/api/admin/referrals', methods=['GET'])
@joli_api_guard
def joli_admin_referrals():
    try:
        rows = (
            supabase.table('referrals')
            .select('id, referrer_id, referred_id, reward_amount, status, created_at, rewarded_at')
            .order('created_at', desc=True)
            .limit(200)
            .execute()
            .data
            or []
        )

        stats_by_referrer = defaultdict(lambda: {'invited': 0, 'rewarded': 0, 'bonus_paid': Decimal(0)})
        for r in rows:
            ref_id = str(r.get('referrer_id') or '').strip()
            if not ref_id:
                continue
            stats_by_referrer[ref_id]['invited'] += 1
            if str(r.get('status') or '').strip().lower() == 'rewarded':
                stats_by_referrer[ref_id]['rewarded'] += 1
                stats_by_referrer[ref_id]['bonus_paid'] += joli_decimal(r.get('reward_amount') or 30000)

        summary = [
            {
                'referrer_id': uid,
                'invited': val['invited'],
                'rewarded': val['rewarded'],
                'bonus_paid': float(val['bonus_paid']),
            }
            for uid, val in sorted(stats_by_referrer.items(), key=lambda item: item[1]['invited'], reverse=True)
        ]

        return jsonify(ok=True, referrals=rows, summary=summary)
    except Exception as exc:
        print('joli_admin_referrals error:', repr(exc), flush=True)
        return jsonify(ok=False, reason='server_error'), 503
        
@app.route('/api/admin/withdraw-status', methods=['POST'])
@joli_api_guard
def joli_admin_withdraw_status():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ok=False, reason='invalid_body'), 400
    item_id = body.get('id')
    status = body.get('status')
    note = body.get('note')
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 1:
        return jsonify(ok=False, reason='invalid_id'), 400
    if item_id > 9223372036854775807:
        return jsonify(ok=False, reason='invalid_id'), 400
    if status not in ('approved', 'rejected', 'paid'):
        return jsonify(ok=False, reason='invalid_status'), 400
    if note is not None and (not isinstance(note, str) or len(note) > 2000):
        return jsonify(ok=False, reason='invalid_note'), 400
    if status == 'paid':
        rpc_data = supabase.rpc('joli_set_withdraw_status', {
            'p_id': item_id, 'p_status': status, 'p_note': note,
        }).execute().data
        if isinstance(rpc_data, dict) and rpc_data.get('ok'):
            withdrawal_obj = rpc_data.get('withdrawal') if isinstance(rpc_data.get('withdrawal'), dict) else {}
            ref_uid = withdrawal_obj.get('user_id')
            if not ref_uid:
                w_res = supabase.table('withdraw_requests').select('user_id').eq('id', item_id).limit(1).execute()
                if w_res.data:
                    ref_uid = w_res.data[0].get('user_id')
            try:
                joli_reward_referrer_on_first_paid(ref_uid)
            except Exception as ref_err:
                print('REFERRAL reward error:', repr(ref_err), flush=True)
            return jsonify(rpc_data), 200
    return joli_rpc('joli_set_withdraw_status', {
        'p_id': item_id, 'p_status': status, 'p_note': note,
    })

@app.route('/', methods=['GET', 'HEAD'])
def home():
    return "Joli Affiliate Server is Running!", 200

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)))
