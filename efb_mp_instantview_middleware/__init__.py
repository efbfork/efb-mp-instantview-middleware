# coding: utf-8
import copy
import json
import logging
from pathlib import Path
import threading
from typing import Any, Dict, Optional, override
import re
import uuid

import yaml
from requests import RequestException

from ehforwarderbot import coordinator, Middleware, Message
from ehforwarderbot.message import LinkAttribute
from ehforwarderbot.types import InstanceID, MessageID, ModuleID
from ehforwarderbot.utils import get_config_path
from . import __version__ as version
from .telegraph import NoPage, Telegraph

RETRY_SECONDS = 30 * 60
"""How long to wait before trying again for an article's page, after one of TRY_AGAIN.
Not a measured value: articles behind WeChat's verification page were still refused after 3 minutes and open after
2 hours. Telegraph's FLOOD_WAIT asked for seconds after 10 new pages in 10 s, and for 51 minutes after 100 in an hour."""

TRY_AGAIN = ('WeChat refused (verification page)', 'telegra.ph refused (FLOOD_WAIT_')
"""The starts of the reasons that pass with time: WeChat hid the article, or Telegraph had too many new pages."""


class MPInstantViewMiddleware(Middleware):
    """
    Middleware - MP InstantView Middleware
    Convert Wechat Official Accounts' url to telegraph to enable
    instant viewl.
    Author: Catbaron <https://github.com/catbaron0>, 
    """

    middleware_id: ModuleID = ModuleID("catbaron.mp_instantview")
    middleware_name: str = "MP InstantView Middleware"
    __version__ = version.__version__
    logger: logging.Logger = logging.getLogger(
        "plugins.%s.MPInstantViewMiddleware" % middleware_id)

    mp_pattern = re.compile(r'(https?:\/\/)?mp.weixin.qq.com\/.*')
    def __init__(self, instance_id: Optional[InstanceID] = None) -> None:
        super().__init__()
        self.config: Dict[str, Any] = self.load_config()
        token: Optional[str] = self.config.get("telegraph_token")
        proxy: Optional[str] = self.config.get("proxy_url")
        self.telegraph = Telegraph(token, proxy)
        self.reading = threading.Lock()  # WeChat is asked for one article at a time.

    def load_config(self) -> Dict[str, Any]:
        config_path: Path = get_config_path(self.middleware_id)
        if not config_path.exists():
            raise FileNotFoundError('The configure file does not exist!')
        with config_path.open('r') as f:
            d: Dict[str, Any] = yaml.load(f, Loader=yaml.SafeLoader)
            if not d:
                raise RuntimeError('Load configure file failed!')
            return d

    @staticmethod
    def is_mp(message: Message) -> bool:
        if not isinstance(message.attributes, LinkAttribute):
            return False
        if not message.chat.vendor_specific.get('is_mp', False):
            return False
        url = message.attributes.url
        if url and url.startswith('https://mp.weixin.qq.com/'):
            return True
        if url and url.startswith('http://mp.weixin.qq.com/'):
            return True
        return False

    @override
    def process_message(self, message: Message) -> Optional[Message]:
        """
        Process a message with middleware
        Args:
            message (:obj:`.Message`): Message object to process
        Returns:
            Optional[:obj:`.Message`]: Processed message or None if discarded.
        """
        if message.deliver_to != coordinator.master or message.edit:
            return message
        # if message.author.name == 'You':
        #     return message
        # if not self.is_mp(message):
        #     return message
        # threading.Thread(
        #     target=self.process_url,
        #     args=(message,),
        #     name=f"MPInstantView thread {message.uid}"
        #     ).start()
        message = self.process_url(message)
        return message

    def process_url(self, message: Message) -> Message:
        mp_url = getattr(message.attributes, 'url', None)
        if not mp_url or not self.mp_pattern.match(mp_url):
            return message
        reason = self.add_page(message)
        if reason:
            self.logger.error('No reading page for an article: %s', reason)
        if reason and reason.startswith(TRY_AGAIN):
            # All articles of one push have the same ID. With its own, the edit finds this message and no other.
            message.uid = MessageID(json.dumps([[message.uid], [str(uuid.uuid5(uuid.NAMESPACE_URL, mp_url))]]))
            edit = copy.copy(message)  # The master channel puts its own objects into the message it gets.
            edit.edit = True
            timer = threading.Timer(RETRY_SECONDS, self.try_again, (edit,))
            timer.daemon = True
            timer.start()
        return message

    def try_again(self, edit: Message) -> None:
        reason = self.add_page(edit)
        if reason:
            self.logger.error('No reading page for an article at the second try: %s', reason)
        else:
            self.logger.info('An article got its reading page at the second try.')
            coordinator.send_message(edit)

    def add_page(self, message: Message) -> Optional[str]:
        """Link the article's page in the message, or return why it gets none, in words for the log."""
        attributes = message.attributes
        assert isinstance(attributes, LinkAttribute)  # Only a link has the URL that process_url has seen.
        asked = 'WeChat'
        try:
            with self.reading:
                page = self.telegraph.process_url(attributes.url)
            asked = 'telegra.ph'
            url = self.telegraph.publish(
                page['title'],
                page['author'],
                page['content']
            )
            attributes.image = url
        except Exception as e:
            # Only the text of NoPage is fit for the log, others can hold the article's address.
            if isinstance(e, NoPage):
                return str(e)
            if isinstance(e, RequestException):
                return f'request to {asked} failed ({type(e).__name__})'
            return f'page not understood ({type(e).__name__})'
