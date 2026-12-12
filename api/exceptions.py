from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    response = exception_handler(exc, context)
    if response is None:
        return None
    if isinstance(response.data, dict) and "detail" not in response.data:
        response.data = {"message": "Request validation failed.", "errors": response.data}
    elif "detail" in response.data:
        response.data = {"message": str(response.data["detail"])}
    return response
