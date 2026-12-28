import pytest
import requests
from ehforwarderbot import Message
from ehforwarderbot.message import LinkAttribute

from efb_mp_instantview_middleware import MPInstantViewMiddleware

URL = 'https://mp.weixin.qq.com/s/example'
CAPTCHA_URL = 'https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?target_url=example'
ARTICLE = '<h1 id="activity-name">Title</h1><div id="js_content">Text%s</div>'
PUBLISHED = '{"ok": true, "result": {"url": "https://telegra.ph/example"}}'


def answer(text, status=200, url=URL):
    response = requests.Response()
    response.status_code, response.url, response.encoding = status, url, 'utf-8'
    response._content = text.encode()
    return response


@pytest.fixture
def process(monkeypatch, caplog):
    """Pass a message through the middleware with fake answers; return it and what was logged."""
    def run(attributes, wechat=None, telegraph=None):
        def fake(outcome):
            def request(*args, **kwargs):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return request

        monkeypatch.setattr(MPInstantViewMiddleware, 'load_config', lambda self: {'telegraph_token': 'token'})
        middleware = MPInstantViewMiddleware()
        monkeypatch.setattr(middleware.telegraph.spider, 'get', fake(wechat))
        monkeypatch.setattr(middleware.telegraph.publisher, 'post', fake(telegraph))
        with caplog.at_level('DEBUG'):
            message = middleware.process_url(Message(attributes=attributes))
        return message, [record.getMessage() for record in caplog.records]
    return run


@pytest.mark.parametrize('wechat, telegraph, reason', [
    (answer('', 403), None, 'WeChat refused (HTTP 403)'),
    (answer('', url=CAPTCHA_URL), None, 'WeChat refused (verification page)'),
    (answer('<h2>环境异常</h2>'), None, 'WeChat refused (verification page)'),
    (requests.ReadTimeout(URL), None, 'request to WeChat failed (ReadTimeout)'),
    (answer(ARTICLE % ''), requests.ConnectionError(URL), 'request to telegra.ph failed (ConnectionError)'),
    (answer('<script>"环境异常"</script>'), None, 'page not understood (#js_content is missing)'),
    (answer(ARTICLE % '<!-- x -->'), None, 'page not understood (Comment in #js_content)'),
    (answer(ARTICLE % ('<p>' * 2000)), None, 'page not understood (RecursionError)'),
    (answer(ARTICLE % ''), answer('{"ok": false, "error": "CONTENT_TOO_BIG"}'),
     'telegra.ph refused (CONTENT_TOO_BIG)'),
    (answer(ARTICLE % ''), answer('<html>', 502), 'telegra.ph refused (HTTP 502)'),
])
def test_article_without_a_page_logs_only_its_reason(process, wechat, telegraph, reason):
    message, logged = process(LinkAttribute(title='Title', url=URL), wechat, telegraph)
    assert logged == ['No reading page for an article: ' + reason]
    assert message.attributes.image is None


def test_article_with_a_page_logs_nothing(process):
    message, logged = process(LinkAttribute(title='Title', url=URL), answer(ARTICLE % ''), answer(PUBLISHED))
    assert message.attributes.image == 'https://telegra.ph/example'
    assert logged == []


@pytest.mark.parametrize('attributes', [None, LinkAttribute(title='Title', url='https://example.com/')])
def test_message_without_an_article_logs_nothing(process, attributes):
    assert process(attributes)[1] == []
