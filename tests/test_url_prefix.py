from app import PrefixMiddleware


class EchoPathApp:
    def __call__(self, environ, start_response):
        body = (
            f"SCRIPT_NAME={environ.get('SCRIPT_NAME', '')};"
            f"PATH_INFO={environ.get('PATH_INFO', '')}"
        ).encode()
        start_response('200 OK', [('Content-Type', 'text/plain')])
        return [body]


def call_wsgi(app, path):
    response = {}

    def start_response(status, headers):
        response['status'] = status
        response['headers'] = headers

    body = b''.join(app({'PATH_INFO': path, 'SCRIPT_NAME': ''}, start_response))
    return response['status'], body.decode()


def test_prefix_middleware_strips_prefix_and_sets_script_name():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/homerepair/properties')

    assert status == '200 OK'
    assert body == 'SCRIPT_NAME=/homerepair;PATH_INFO=/properties'


def test_prefix_middleware_maps_prefix_root_to_app_root():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/homerepair')

    assert status == '200 OK'
    assert body == 'SCRIPT_NAME=/homerepair;PATH_INFO=/'


def test_prefix_middleware_rejects_paths_outside_prefix():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/projects')

    assert status == '404 Not Found'
    assert body == 'Not Found'


def test_url_generation_uses_script_name_prefix(client):
    response = client.get('/', environ_overrides={'SCRIPT_NAME': '/homerepair'})

    assert response.status_code == 200
    assert b'href="/homerepair/properties"' in response.data
    assert b'href="/homerepair/static/css/style.css"' in response.data
