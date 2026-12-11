"""Normalize Persian public paths emitted as raw escapes by the LSWSGI adapter.

Conforming WSGI adapters have already unquoted PATH_INFO; leave those alone.
"""
from urllib.parse import unquote_to_bytes


_PERSIAN_PATHS = {
    '/راهنمای-شروع', '/درباره-بومیا', '/پرسش-های-متداول', '/تماس-با-ما', '/حریم-خصوصی',
    '/ویترین', '/شروع',
}
_PERSIAN_PREFIXES = ('/ویترین/', '/ایده/', '/شروع/')


class BlogPathMiddleware:
    def __init__(self, application):
        self.application = application

    def __call__(self, environ, start_response):
        path = environ.get('PATH_INFO', '')
        if '%' in path and path.isascii():
            raw = unquote_to_bytes(path)
            try:
                decoded = raw.decode('utf-8')
            except UnicodeDecodeError:
                decoded = ''
            blog_path = path.startswith('/blog/') and not decoded.isascii()
            public_path = (decoded in _PERSIAN_PATHS or decoded.startswith(_PERSIAN_PREFIXES))
            if blog_path or (public_path and path.count('/') == decoded.count('/')):
                environ = dict(environ)
                # PEP 3333 transports URL bytes as Latin-1 in WSGI strings.
                environ['PATH_INFO'] = raw.decode('latin-1')
        return self.application(environ, start_response)
