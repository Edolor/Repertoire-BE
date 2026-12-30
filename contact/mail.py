import os

from django.conf import settings
from django.core.mail import send_mail


def contact_response(name, email):
    """Sends a response to a saved email in the database"""
    subject = "Thank you for reaching out!"
    email_from = settings.EMAIL_HOST_USER
    recipient_list = [email]
    message = """
    Dear {},

    Thank you for reaching out to me through my portfolio website. I appreciate your interest in my work and I am thrilled to hear from you.

    I have received your message and I am currently reviewing your inquiry. I will get back to you as soon as possible to answer any questions you may have or to discuss your project further.

    In the meantime, please feel free to explore my portfolio and get a better sense of my style and capabilities. If you have any urgent matters, please don't hesitate to send me further emails.

    Thank you again for taking the time to reach out to me. I look forward to the opportunity to work with you and bring your ideas to life.

    Best regards,
    {}
    """.format(name, os.getenv("FULL_NAME"))

    send_mail(
        subject,
        message,
        email_from,
        recipient_list,
        fail_silently=False,
    )

    return True

def personal_message(name, email, message, is_spam=False):
    """Sends a response to a saved email to myself"""
    subject = "You have a message!"
    email_from = settings.EMAIL_HOST_USER
    recipient_list = [os.getenv("PERSONAL_EMAIL")]
    message = """
    Name: {},

    Email: {},

    Message: {}

    {}
    """.format(
        name,
        email,
        message,
        "This looks like spam, so no automated response was sent. It is in the console's spam box."
        if is_spam
        else "An automated response has been sent out.",
    )

    send_mail(
        subject,
        message,
        email_from,
        recipient_list,
        fail_silently=False,
    )

    return True