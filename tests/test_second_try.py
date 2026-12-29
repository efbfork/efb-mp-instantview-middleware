import threading
import time

import pytest
from ehforwarderbot import Message, MsgType, coordinator
from ehforwarderbot.channel import MasterChannel
from ehforwarderbot.chat import PrivateChat
from ehforwarderbot.message import LinkAttribute
from test_no_page import ARTICLE, CAPTCHA_URL, PUBLISHED, URL, answer

from efb_mp_instantview_middleware import MPInstantViewMiddleware

PUSH_ID = '[["123"]]'
PAGE = answer(ARTICLE % '')
REFUSED = answer('', url=CAPTCHA_URL)
NO_PAGE = 'No reading page for an article: WeChat refused (verification page)'


class Bridge(MasterChannel):
    """The channels around the middleware, and WeChat's answers to it."""
    channel_name, channel_emoji, channel_id = 'Master', 'M', 'tests.master'
    send_status = poll = stop_polling = None

    def __init__(self, monkeypatch):
        self.answers, self.asked, self.sent, self.timers = [], [], [], []
        self.published = []  # Telegraph's answers that are not a page.
        self.reading = threading.Lock()
        monkeypatch.setattr(MPInstantViewMiddleware, 'load_config', lambda self: {'telegraph_token': 'token'})
        middleware = MPInstantViewMiddleware()
        monkeypatch.setattr(middleware.telegraph.spider, 'get', self.wechat)
        monkeypatch.setattr(middleware.telegraph.publisher, 'post',
                            lambda *args, **kwargs: self.published.pop(0) if self.published else answer(PUBLISHED))
        monkeypatch.setattr(threading.Timer, 'start', lambda timer: self.timers.append(timer))
        monkeypatch.setattr(coordinator, 'master', self, raising=False)
        monkeypatch.setattr(coordinator, 'middlewares', [middleware])

    def wechat(self, url, **kwargs):
        assert self.reading.acquire(blocking=False), 'two articles are read at a time'
        time.sleep(.05)
        self.asked.append(url)
        self.reading.release()
        return self.answers.pop(0)

    def send_message(self, msg):
        self.sent.append((msg.uid, msg.edit, msg.attributes.url, msg.attributes.image))

    def push(self, *urls, edit=False):
        """Send articles as the WeChat channel does: those of one push have the same ID."""
        chat = PrivateChat(module_id='tests.wechat', uid='account', name='Account')
        for url in urls:
            coordinator.send_message(Message(
                type=MsgType.Link, attributes=LinkAttribute(title='Title', image='cover', url=url),
                chat=chat, author=chat.other, deliver_to=self, uid=PUSH_ID, edit=edit))

    def pass_time(self):
        """Run what waits for its time, all at once, and return what was sent by it."""
        before, waiting = len(self.sent), self.timers[:]
        for timer in waiting:
            timer.interval = 0
            threading.Thread.start(timer)
        for timer in waiting:
            timer.join()
        return self.sent[before:]


@pytest.fixture
def bridge(monkeypatch, caplog):
    caplog.set_level('INFO')
    return Bridge(monkeypatch)


def test_refused_article_goes_out_at_once_and_gets_its_page_later(bridge, caplog):
    bridge.answers = [REFUSED, PAGE]
    bridge.push(URL)
    [(uid, *first)] = bridge.sent
    assert first == [False, URL, 'cover']
    assert [timer.daemon for timer in bridge.timers] == [True]
    assert bridge.pass_time() == [(uid, True, URL, 'https://telegra.ph/example')]
    assert bridge.asked == [URL, URL]
    assert caplog.messages == [NO_PAGE, 'An article got its reading page at the second try.']


def test_edits_find_only_the_refused_articles_of_a_push(bridge):
    bridge.answers = [PAGE, REFUSED, REFUSED, PAGE, PAGE]
    bridge.push(URL + 'a', URL + 'b', URL + 'c')
    a, b, c = [uid for uid, *_ in bridge.sent]
    assert a == PUSH_ID
    assert len({a, b, c}) == 3
    assert sorted((uid, url) for uid, _, url, _ in bridge.pass_time()) == sorted([(b, URL + 'b'), (c, URL + 'c')])


def test_article_refused_twice_is_left_alone(bridge, caplog):
    bridge.answers = [REFUSED, REFUSED]
    bridge.push(URL)
    assert bridge.pass_time() == []
    assert len(bridge.timers) == 1
    assert caplog.messages == [
        NO_PAGE, 'No reading page for an article at the second try: WeChat refused (verification page)']


def test_only_a_flood_wait_of_telegraph_is_tried_again(bridge):
    bridge.answers = [PAGE, PAGE, PAGE]
    bridge.published = [answer('{"ok": false, "error": "FLOOD_WAIT_5"}'),
                        answer('{"ok": false, "error": "CONTENT_TOO_BIG"}')]
    bridge.push(URL + 'a', URL + 'b')
    assert [sent[1:] for sent in bridge.sent] == [(False, URL + 'a', 'cover'), (False, URL + 'b', 'cover')]
    assert len(bridge.timers) == 1
    assert bridge.pass_time() == [(bridge.sent[0][0], True, URL + 'a', 'https://telegra.ph/example')]


def test_edit_passes_untouched(bridge):
    bridge.push(URL, edit=True)
    assert bridge.sent == [(PUSH_ID, True, URL, 'cover')]
    assert bridge.asked == []
