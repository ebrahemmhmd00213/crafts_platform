from rest_framework.exceptions import ValidationError
from rest_framework.views import exception_handler


def custom_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return response

    # ValidationError('نص') بيرجع قائمة: نحوّله إلى {'error': 'نص'}
    if isinstance(exc, ValidationError) and isinstance(response.data, list):
        response.data = {'error': ' '.join(str(m) for m in response.data)}

    # رسائل مثل 403/404/401 بتيجي في 'detail': نضيف 'error' بجانبه (لا نحذفه)
    elif isinstance(response.data, dict) and 'detail' in response.data:
        response.data.setdefault('error', str(response.data['detail']))

    return response