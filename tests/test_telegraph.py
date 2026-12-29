import json
from types import SimpleNamespace

import pytest

from efb_mp_instantview_middleware.telegraph import NoPage, Telegraph

ARTICLE = '<h1 id="activity-name">%s</h1><div id="js_content">%s</div>'
SHARE_POST = '''
<h1 id="activity-name">Title</h1><p id="js_share_notice"> 分享一篇文章。 </p>
<div id="js_share_content">
  <div id="js_share_author">Account</div>
  <span id="original_panel_title">Shared article</span><span>原创</span>
  <div id="js_content"></div>
  <span data-url="http://mp.weixin.qq.com/s?a=1&amp;b=2" id="js_share_source">阅读全文</span>
</div>'''


@pytest.fixture
def publish(monkeypatch):
    """Publish an article with fake answers; return the address it got and all pages by their address."""
    def run(html, errors=()):
        telegraph, pages, errors = Telegraph('token', None), {}, list(errors)

        def post(url, data, timeout):
            if errors:
                return SimpleNamespace(json=lambda: {'ok': False, 'error': errors.pop(0)})
            assert len(data['content'].encode()) <= 65536
            address = f'https://telegra.ph/{len(pages)}'
            pages[address] = data['title'], json.loads(data['content'])
            return SimpleNamespace(json=lambda: {'ok': True, 'result': {'url': address}})

        monkeypatch.setattr(telegraph.publisher, 'post', post)
        monkeypatch.setattr(telegraph.spider, 'get', lambda url, timeout: SimpleNamespace(text=html))
        return telegraph.publish(**telegraph.process_url('https://mp.weixin.qq.com/s/example')), pages
    return run


def test_long_article_is_spread_over_linked_pages(publish):
    body = ''.join(f'<p class="x">第{i}段<img class="x" data-src="https://example.com/{i}"></p>' for i in range(2000))
    address, pages = publish(ARTICLE % ('长' * 300, f'<section style="x"><section>{body}</section></section>'))
    titles, nodes = [], []
    while address:
        title, content = pages[address]
        titles.append(title)
        address = None
        if len(titles) < len(pages):
            link = content.pop()['children'][0]
            assert link['children'] == ['下一页']
            address = link['attrs']['href']
        nodes += content
    assert titles == ['长' * 250 + f' ({n}/3)' for n in (1, 2, 3)]
    assert nodes == [
        {'tag': 'p', 'children': [f'第{i}段', {'tag': 'img', 'attrs': {'src': f'https://example.com/{i}'}}]}
        for i in range(2000)
    ]


def test_styled_text_stays_in_its_line(publish):
    body = '<p><span>One <span>line </span></span><strong><span>of </span></strong><font>text</font><br>next</p>'
    address, pages = publish(ARTICLE % ('Title', body))
    assert pages[address][1] == [{'tag': 'p', 'children': [{'tag': 'p', 'children': [
        'One ', 'line ', {'tag': 'strong', 'children': ['of ']}, 'text', {'tag': 'br'}, 'next']}]}]


def test_refused_token_is_tried_once_more(publish):
    address, pages = publish(ARTICLE % ('Title', 'Text'), ['ACCESS_TOKEN_INVALID'])
    assert pages[address] == ('Title', [{'tag': 'p', 'children': ['Text']}])
    with pytest.raises(NoPage, match='ACCESS_TOKEN_INVALID'):
        publish(ARTICLE % ('Title', 'Text'), ['ACCESS_TOKEN_INVALID'] * 2)


def test_share_post_quotes_the_shared_article(publish):
    address, pages = publish(SHARE_POST)
    assert pages[address] == ('Title', [
        {'tag': 'p', 'children': ['分享一篇文章。']},
        {'tag': 'blockquote', 'children': [
            {'tag': 'p', 'children': ['Account']},
            {'tag': 'p', 'children': [
                {'tag': 'a', 'attrs': {'href': 'http://mp.weixin.qq.com/s?a=1&b=2'}, 'children': ['Shared article']}
            ]}
        ]}
    ])
