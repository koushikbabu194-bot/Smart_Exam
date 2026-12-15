"""Check your email setup:  python test_email.py"""
import mailer

if not mailer.is_configured():
    print("Fill GOOGLE_SCRIPT_URL and GOOGLE_SCRIPT_SECRET in otp_settings.json first.")
else:
    to = input("Send a test email to: ").strip()
    try:
        mailer.deliver(to, "SmartExam test", "Your email setup works.")
        print("Sent. Check the inbox and the Spam folder.")
    except Exception as error:
        print("Failed:", error)
