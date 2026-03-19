import base64
import json
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
from urllib import error, request

from django.conf import settings


class MpesaError(Exception):
    pass


def _auth_header():
    consumer_key = settings.MPESA_CONSUMER_KEY
    consumer_secret = settings.MPESA_CONSUMER_SECRET
    if not consumer_key or not consumer_secret:
        raise MpesaError("M-Pesa consumer key and secret are not configured.")

    credentials = f"{consumer_key}:{consumer_secret}".encode("utf-8")
    encoded = base64.b64encode(credentials).decode("utf-8")
    return {"Authorization": f"Basic {encoded}"}


def get_access_token():
    token_url = f"{settings.MPESA_BASE_URL}/oauth/v1/generate?grant_type=client_credentials"
    req = request.Request(token_url, headers=_auth_header(), method="GET")

    try:
        with request.urlopen(req, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except error.URLError as exc:
        raise MpesaError(f"Could not get M-Pesa access token: {exc}") from exc

    token = payload.get("access_token")
    if not token:
        raise MpesaError("M-Pesa access token response was missing access_token.")
    return token


def normalize_phone_number(phone_number):
    digits = "".join(ch for ch in phone_number if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        return f"254{digits[1:]}"
    if digits.startswith("254") and len(digits) == 12:
        return digits
    if digits.startswith("7") and len(digits) == 9:
        return f"254{digits}"
    raise MpesaError("Enter a valid Safaricom number like 07XXXXXXXX or 2547XXXXXXXX.")


def stk_push(order):
    shortcode = settings.MPESA_SHORTCODE
    passkey = settings.MPESA_PASSKEY
    callback_url = settings.MPESA_CALLBACK_URL
    if not shortcode or not passkey or not callback_url:
        raise MpesaError("M-Pesa shortcode, passkey, or callback URL is not configured.")

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    password = base64.b64encode(f"{shortcode}{passkey}{timestamp}".encode("utf-8")).decode("utf-8")
    phone_number = normalize_phone_number(order.phone_number)
    token = get_access_token()

    amount = int(order.total_amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    payload = {
        "BusinessShortCode": shortcode,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": amount,
        "PartyA": phone_number,
        "PartyB": shortcode,
        "PhoneNumber": phone_number,
        "CallBackURL": callback_url,
        "AccountReference": order.order_code,
        "TransactionDesc": f"Payment for order {order.order_code}",
    }
    url = f"{settings.MPESA_BASE_URL}/mpesa/stkpush/v1/processrequest"
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    req = request.Request(url, data=body, headers=headers, method="POST")

    try:
        with request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except error.URLError as exc:
        raise MpesaError(f"Could not initiate M-Pesa payment: {exc}") from exc
