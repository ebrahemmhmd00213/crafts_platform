from django.contrib.auth import get_user_model

from orders.notifications import _send

PREVIEW_LENGTH = 60


def notify_new_message(message):
    """إشعار الطرف التاني برسالة جديدة."""
    conversation = message.conversation
    if message.sender_id == conversation.customer_id:
        recipient_id = conversation.technician_id
    else:
        recipient_id = conversation.customer_id

    recipient = get_user_model().objects.filter(pk=recipient_id).first()
    if recipient is None:
        return
    _send(
        recipient,
        title='رسالة جديدة',
        body=message.content[:PREVIEW_LENGTH],     # شيله لو مش عايز المحتوى يظهر على شاشة القفل
        data={
            'type': 'new_message',
            'conversation_id': str(conversation.id),
            'order_id': str(conversation.order_id),
        },
    )