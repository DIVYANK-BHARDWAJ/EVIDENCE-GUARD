"""Transactional email through Brevo. The browser never calls Brevo."""

from __future__ import annotations

import os
from dataclasses import dataclass


class EmailDeliveryError(Exception):
    """Brevo could not accept the message. The message must not include the API key."""


@dataclass
class EmailService:
    def send_registration_verification(self, *, to_email: str, full_name: str, username: str, code: str) -> None:
        self._send(
            to_email=to_email,
            subject="EvidenceGuard // Verify Operator Account",
            text=_registration_text(full_name, username, to_email, code),
            html=_registration_html(full_name, username, to_email, code),
        )

    def send_login_otp(self, *, to_email: str, full_name: str, method: str, code: str, resent: bool = False) -> None:
        label = "FACE ID" if method == "face" else "PASSWORD"
        if resent:
            self._send(
                to_email=to_email,
                subject="EvidenceGuard // New Login Code",
                text=_resend_text(full_name, label, code),
                html=_resend_html(full_name, label, code),
            )
            return
        self._send(
            to_email=to_email,
            subject="EvidenceGuard // Login Verification",
            text=_login_text(full_name, label, code),
            html=_login_html(full_name, label, code),
        )

    def send_email_change(self, *, to_email: str, full_name: str, username: str, code: str) -> None:
        self._send(
            to_email=to_email,
            subject="EvidenceGuard // Confirm New Email",
            text=_email_change_text(full_name, username, to_email, code),
            html=_email_change_html(full_name, username, to_email, code),
        )

    def send_account_approved(self, *, to_email: str, full_name: str, username: str) -> None:
        self._send(
            to_email=to_email,
            subject="EvidenceGuard // Operator Access Approved",
            text=_approved_text(full_name, username),
            html=_approved_html(full_name, username),
        )

    def send_security_notification(self, *, to_email: str, full_name: str, message: str) -> None:
        self._send(
            to_email=to_email,
            subject="EvidenceGuard // Security Notice",
            text=_security_text(full_name, message),
            html=_security_html(full_name, message),
        )

    def _send(self, *, to_email: str, subject: str, text: str, html: str) -> None:
        sender = os.getenv("BREVO_SENDER_EMAIL", "").strip()
        sender_name = os.getenv("BREVO_SENDER_NAME", "EvidenceGuard").strip() or "EvidenceGuard"
        if not sender:
            raise EmailDeliveryError("Email delivery is not configured")
        api_key = os.getenv("BREVO_API_KEY", "").strip()
        if api_key:
            self._send_api(
                to_email=to_email,
                sender=sender,
                sender_name=sender_name,
                subject=subject,
                text=text,
                html=html,
                api_key=api_key,
            )
            return
        smtp_key = os.getenv("BREVO_SMTP_KEY", "").strip()
        if smtp_key:
            self._send_smtp(
                to_email=to_email,
                sender=sender,
                sender_name=sender_name,
                subject=subject,
                text=text,
                html=html,
                smtp_key=smtp_key,
            )
            return
        raise EmailDeliveryError("Email delivery is not configured")

    def _send_api(
        self,
        *,
        to_email: str,
        sender: str,
        sender_name: str,
        subject: str,
        text: str,
        html: str,
        api_key: str,
    ) -> None:
        import httpx

        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key, "accept": "application/json", "content-type": "application/json"},
            json={
                "sender": {"email": sender, "name": sender_name},
                "to": [{"email": to_email}],
                "subject": subject,
                "htmlContent": html,
                "textContent": text,
            },
            timeout=15.0,
        )
        if response.status_code >= 400:
            raise EmailDeliveryError("Email delivery failed")

    def _send_smtp(
        self,
        *,
        to_email: str,
        sender: str,
        sender_name: str,
        subject: str,
        text: str,
        html: str,
        smtp_key: str,
    ) -> None:
        import smtplib
        from email.message import EmailMessage

        login = os.getenv("BREVO_SMTP_LOGIN", "").strip() or sender
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = f"{sender_name} <{sender}>"
        message["To"] = to_email
        message.set_content(text)
        message.add_alternative(html, subtype="html")
        try:
            with smtplib.SMTP("smtp-relay.brevo.com", 587, timeout=20) as smtp:
                smtp.starttls()
                smtp.login(login, smtp_key)
                smtp.send_message(message)
        except Exception as exc:
            raise EmailDeliveryError("Email delivery failed") from exc


_service = EmailService()


def get_email_service() -> EmailService:
    return _service


def _esc(value: str) -> str:
    return (
        (value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _digits(code: str, color: str, border: str) -> str:
    cells = []
    for digit in code:
        cells.append(
            f'<td style="width:42px;height:54px;border:1px solid {border};background:#070b09;'
            f'color:{color};font-size:28px;font-weight:700;text-align:center;font-family:Consolas,Courier,monospace;">'
            f"{_esc(digit)}</td>"
        )
    gap = '<td style="width:8px;font-size:0;line-height:0;">&nbsp;</td>'
    return (
        '<table role="presentation" cellspacing="0" cellpadding="0" style="margin:18px auto;"><tr>'
        + gap.join(cells)
        + "</tr></table>"
    )


def _frame(*, page: str, card: str, accent: str, kicker: str, title: str, body: str, footer: str) -> str:
    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:{page};">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{page};padding:28px 12px;">
<tr><td align="center">
<table role="presentation" width="560" cellspacing="0" cellpadding="0" style="width:560px;max-width:560px;background:{card};border:1px solid {accent};border-top:6px solid {accent};">
<tr><td style="padding:22px 28px 8px;font-family:Consolas,Courier,monospace;color:{accent};letter-spacing:3px;font-size:12px;">EVIDENCEGUARD</td></tr>
<tr><td style="padding:0 28px 4px;font-family:Arial,Helvetica,sans-serif;color:#8ea198;font-size:11px;letter-spacing:1px;">{kicker}</td></tr>
<tr><td style="padding:0 28px 16px;font-family:Arial,Helvetica,sans-serif;color:#f4f7f5;font-size:22px;line-height:1.3;">{title}</td></tr>
<tr><td style="padding:0 28px 24px;font-family:Arial,Helvetica,sans-serif;color:#d7e6dc;font-size:14px;line-height:1.6;">{body}</td></tr>
<tr><td style="padding:14px 28px;background:#070b09;font-family:Consolas,Courier,monospace;color:#6d7f74;font-size:11px;letter-spacing:1px;">{footer}</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def _row(label: str, value: str) -> str:
    return (
        '<tr>'
        f'<td style="padding:6px 0;color:#8ea198;font-family:Consolas,Courier,monospace;font-size:11px;letter-spacing:1px;">{label}</td>'
        f'<td style="padding:6px 0;color:#f4f7f5;font-family:Consolas,Courier,monospace;font-size:13px;text-align:right;">{value}</td>'
        "</tr>"
    )


def _registration_text(full_name: str, username: str, email: str, code: str) -> str:
    return (
        "EVIDENCEGUARD\nSECURE OPERATOR REGISTRATION\n\n"
        f"Hello {full_name},\n\n"
        f"An operator profile was created for {username} ({email}).\n"
        f"Verification code: {' '.join(code)}\n"
        "This code expires in 10 minutes.\n\n"
        "If you did not create this account, ignore this message.\n"
    )


def _login_text(full_name: str, method: str, code: str) -> str:
    return (
        "EVIDENCEGUARD\nLOGIN VERIFICATION REQUIRED\n\n"
        f"Hello {full_name},\n\n"
        f"Primary identity verification succeeded via {method}.\n"
        f"Login code: {' '.join(code)}\n"
        "This code expires in 5 minutes.\n"
        "After this code, Face ID is required before the session opens.\n"
    )


def _resend_text(full_name: str, method: str, code: str) -> str:
    return (
        "EVIDENCEGUARD\nLOGIN CODE RETRANSMISSION\n\n"
        f"Hello {full_name},\n\n"
        "The previous login code is void.\n"
        f"Authentication method: {method}\n"
        f"New login code: {' '.join(code)}\n"
        "This code expires in 5 minutes.\n"
    )


def _email_change_text(full_name: str, username: str, email: str, code: str) -> str:
    return (
        "EVIDENCEGUARD\nCONFIRM NEW EMAIL\n\n"
        f"Hello {full_name},\n\n"
        f"Operator {username} requested this address: {email}.\n"
        f"Confirmation code: {' '.join(code)}\n"
        "The previous email stays active until this code is confirmed.\n"
        "This code expires in 10 minutes.\n"
    )


def _approved_text(full_name: str, username: str) -> str:
    return (
        "EVIDENCEGUARD\nOPERATOR ACCESS APPROVED\n\n"
        f"Hello {full_name},\n\n"
        f"Operator {username} is cleared for EvidenceGuard.\n"
        "Sign in with your password, the email code, and Face ID.\n"
    )


def _security_text(full_name: str, message: str) -> str:
    return f"EVIDENCEGUARD\nSECURITY NOTICE\n\nHello {full_name},\n\n{message}\n"


def _registration_html(full_name: str, username: str, email: str, code: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        "<p style=\"margin:0 0 12px;\">An EvidenceGuard operator profile has been created. Confirm that this channel belongs to you.</p>"
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
        + _row("OPERATOR", _esc(username))
        + _row("EMAIL", _esc(email))
        + _row("STATUS", "EMAIL VERIFICATION REQUIRED")
        + "</table>"
        + _digits(code, "#3dff9a", "#1f6b45")
        + '<p style="margin:0;color:#8ea198;">CODE EXPIRES IN 10 MINUTES. If you did not create this account, ignore this message.</p>'
    )
    return _frame(
        page="#07110c",
        card="#101613",
        accent="#3dff9a",
        kicker="IDENTITY CHANNEL  /  01",
        title="Secure operator registration",
        body=body,
        footer="EVIDENCEGUARD // SECURE ACCESS CONTROL",
    )


def _login_html(full_name: str, method: str, code: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        "<p style=\"margin:0 0 12px;\">Primary identity verification succeeded. Enter this code, then complete Face ID.</p>"
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
        + _row("METHOD", _esc(method))
        + _row("NEXT GATE", "FACE ID")
        + _row("EXPIRES", "5 MINUTES")
        + "</table>"
        + _digits(code, "#ffb020", "#8a5a12")
        + '<p style="margin:0;color:#8ea198;">Never share this code. EvidenceGuard will not ask for it by phone.</p>'
    )
    return _frame(
        page="#100d07",
        card="#16130e",
        accent="#ffb020",
        kicker="ACCESS CORRIDOR  /  02",
        title="Login verification required",
        body=body,
        footer="EVIDENCEGUARD // ONE CODE, THEN FACE ID",
    )


def _resend_html(full_name: str, method: str, code: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        '<p style="margin:0 0 12px;padding:10px 12px;background:#1a1020;border-left:4px solid #c084fc;">The previous login code is void. Use only the code in this transmission.</p>'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
        + _row("METHOD", _esc(method))
        + _row("TRANSMISSION", "REPLACEMENT")
        + _row("EXPIRES", "5 MINUTES")
        + "</table>"
        + _digits(code, "#e9d5ff", "#6b21a8")
    )
    return _frame(
        page="#100814",
        card="#160f1c",
        accent="#c084fc",
        kicker="RETRANSMISSION  /  03",
        title="A new login code was issued",
        body=body,
        footer="EVIDENCEGUARD // PRIOR CODE CANCELLED",
    )


def _email_change_html(full_name: str, username: str, email: str, code: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        "<p style=\"margin:0 0 12px;\">A new email channel was requested. The current address stays authoritative until this code is confirmed.</p>"
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
        + _row("OPERATOR", _esc(username))
        + _row("NEW CHANNEL", _esc(email))
        + _row("EXPIRES", "10 MINUTES")
        + "</table>"
        + _digits(code, "#67e8f9", "#155e75")
    )
    return _frame(
        page="#071014",
        card="#0e171b",
        accent="#22d3ee",
        kicker="CHANNEL TRANSFER  /  04",
        title="Confirm the new email",
        body=body,
        footer="EVIDENCEGUARD // OLD EMAIL REMAINS UNTIL CONFIRMED",
    )


def _approved_html(full_name: str, username: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:8px 0 16px;background:#07110c;border:1px solid #1f6b45;">'
        '<tr><td style="padding:16px;text-align:center;color:#3dff9a;font-family:Consolas,Courier,monospace;letter-spacing:2px;font-size:13px;">CLEARANCE GRANTED</td></tr>'
        "</table>"
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
        + _row("OPERATOR", _esc(username))
        + _row("STATE", "ACTIVE")
        + _row("ENTRY", "PASSWORD + EMAIL CODE + FACE ID")
        + "</table>"
    )
    return _frame(
        page="#07110c",
        card="#101a14",
        accent="#86efac",
        kicker="CLEARANCE DESK  /  05",
        title="Operator access approved",
        body=body,
        footer="EVIDENCEGUARD // AUTHORIZED OPERATOR",
    )


def _security_html(full_name: str, message: str) -> str:
    body = (
        f"<p style=\"margin:0 0 12px;\">Hello {_esc(full_name)},</p>"
        '<p style="margin:0;padding:12px 14px;background:#1a0c0c;border-left:4px solid #f87171;color:#fecaca;">'
        f"{_esc(message)}</p>"
        '<p style="margin:14px 0 0;color:#8ea198;">If you did not make this change, sign in and contact an EvidenceGuard administrator.</p>'
    )
    return _frame(
        page="#140808",
        card="#1a1010",
        accent="#f87171",
        kicker="SECURITY WATCH  /  06",
        title="Security notice",
        body=body,
        footer="EVIDENCEGUARD // ACCOUNT PROTECTION",
    )
