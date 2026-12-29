import json
import requests
from typing import Dict, List, Optional, TypedDict, Union
from bs4 import BeautifulSoup as bs
from bs4 import Tag, NavigableString
from bs4.element import PageElement


# Telegraph takes 65,536 bytes of content for a page, counted as sent. The rest is room for the link to the next page.
PAGE_SIZE = 64000

# Tags that only style their text. Telegraph has none of them, and a paragraph in their place breaks the line.
STYLE_TAGS = ('span', 'font')


class Element(TypedDict, total=False):
    '''A Telegraph node that is not plain text.'''
    tag: str
    attrs: Dict[str, str]
    children: List['Node']


Node = Union[str, Element]


class Page(TypedDict):
    title: str
    author: str
    content: List[Node]


def dump(content: Union[Node, List[Node]]) -> str:
    return json.dumps(content, ensure_ascii=False, separators=(',', ':'))


class NoPage(Exception):
    '''Why an article gets no page, in words for the log: nothing of the article itself.'''


class Telegraph:
    def __init__(self, token: Optional[str], proxy: Optional[str]) -> None:
        self.tags = {
            'a', 'aside', 'b', 'blockquote', 'br', 'code',
            'em', 'figcaption', 'figure', 'h3', 'h4', 'hr',
            'i', 'img', 'li', 'ol', 'p', 'pre',
            's', 'strong', 'u', 'ul', 'video'
        }
        self.publish_url = 'https://api.telegra.ph/createPage'
        self.token = token
        # self.spider = urllib3.PoolManager(cert_reqs="CERT_REQUIRED", ca_certs=certifi.where())
        self.spider = requests.Session()
        self.spider.headers.update({
            'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 13_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/13.1.1 Mobile/15E148 Safari/604.1'
        })
        self.publisher = requests.Session()
        if proxy:
            self.publisher.proxies = {
                'http': proxy,
                'https': proxy
            }

    def publish(self, title: str, author: str, content: List[Node]):
        '''
        :param title: str, title of telegraph page
        :param author: str, author of the page
        :param content: List[Node], a list of telegraph nodes.
            A telegraph node is a Dict including attributes of:
                tag (String)
                Name of the DOM element. Available tags:
                    a, aside, b, blockquote, br, code, em, figcaption,
                    figure, h3, h4, hr, i, iframe, img, li, ol, p, pre,
                    s, strong, u, ul, video.
                attrs (Object)
                    Optional. Attributes of the DOM element.
                    Key of object represents name of attribute,
                    value represents value of attribute.
                    Available attributes: href, src.
                children (Array of Node)
                    Optional. List of child nodes for the DOM element.
        '''
        pages = self.split(content)
        url = None
        # The last page goes first: each page links the one after it.
        for number in range(len(pages), 0, -1):
            nodes = pages[number - 1]
            if url:
                nodes.append({'tag': 'p', 'children': [{'tag': 'a', 'attrs': {'href': url}, 'children': ['下一页']}]})
            mark = f' ({number}/{len(pages)})' if len(pages) > 1 else ''
            url = self.create_page(title[:256 - len(mark)] + mark, author, nodes)
        return url

    def create_page(self, title: str, author: str, content: List[Node]):
        fields = {
            'path': title,
            'return_content': 'true',
            'access_token': self.token,
            'title': title,
            'author_name': author,
            'content': dump(content)
        }
        # response = self.http.request('POST', self.publish_url, fields=fields).data.decode('utf-8')
        # response = json.loads(response)
        for _ in range(2):
            response = self.publisher.post(self.publish_url, data=fields, timeout=(10, 20))
            try:
                answer = response.json()
            except ValueError:
                raise NoPage(f'telegra.ph refused (HTTP {response.status_code})') from None
            if answer.get('error') != 'ACCESS_TOKEN_INVALID':
                break
        if 'result' not in answer:
            raise NoPage(f'telegra.ph refused ({answer.get("error")})')
        return answer['result']['url']

    def split(self, content: List[Node]) -> List[List[Node]]:
        '''
        Spread nodes over pages. A node too big for a page is replaced by its children.
        '''
        pages: List[List[Node]] = []
        room = 0
        rest = content[::-1]
        while rest:
            node = rest.pop()
            size = len(dump(node).encode()) + 1
            if size > PAGE_SIZE and isinstance(node, dict) and node.get('children'):
                rest.extend(node['children'][::-1])
                continue
            if size > room:
                pages.append([])
                room = PAGE_SIZE
            pages[-1].append(node)
            room -= size
        return pages

    def tag2node(self, tag: PageElement) -> Node:
        if type(tag) == NavigableString:
            return str(tag)
        if isinstance(tag, NavigableString):
            raise NoPage(f'page not understood ({type(tag).__name__} in #js_content)')
        assert isinstance(tag, Tag)  # bs4 has no other kinds of element.
        node: Element = {}
        tag_name = tag.name
        if tag_name == 'br':
            return {'tag': 'br'}
        if tag_name == 'script':
            return ''
        if tag_name == 'iframe':
            node['tag'] = "a"
            href = str(tag.attrs.get('data-src', tag.attrs.get('src', '')))
            node['attrs'] = {'href': href}
            node['children'] = [href]
            return node
        node['tag'] = tag_name if tag_name in self.tags else 'p'
        # Telegraph knows no other attributes.
        attrs = {name: str(tag[name]) for name in ('href', 'src') if name in tag.attrs}
        if tag_name == 'img':
            attrs['src'] = str(tag.get('data-src', ''))
        if attrs:
            node['attrs'] = attrs

        if len(tag) > 0:
            node['children'] = self.child_nodes(tag)
        return node

    def child_nodes(self, tag: Tag) -> List[Node]:
        nodes: List[Node] = []
        for child in tag:
            if isinstance(child, Tag) and child.name in STYLE_TAGS:
                nodes += self.child_nodes(child)
            elif child:
                nodes.append(self.tag2node(child))
        return nodes

    @staticmethod
    def shared(soup: bs) -> List[Node]:
        '''
        A post that shares another article: its own line, and a quote that links the article
        '''
        def text(name: str):
            return soup.select(name)[0].text.strip()

        link = {'href': str(soup.select('#js_share_source')[0]['data-url'])}
        return [
            {'tag': 'p', 'children': [text('#js_share_notice')]},
            {'tag': 'blockquote', 'children': [
                {'tag': 'p', 'children': [text('#js_share_author')]},
                {'tag': 'p', 'children': [{'tag': 'a', 'attrs': link, 'children': [text('#original_panel_title')]}]}
            ]}
        ]

    def process_url(self, url: str) -> Page:
        '''
        Return author, title and content from a given url
        '''
        # res = self.spider.request('get', url)
        # soup = bs(res.data.decode('utf-8'), features="html.parser")
        res = self.spider.get(url, timeout=(10, 20))
        soup = bs(res.text, features="html.parser")

        try:
            title = soup.select('#activity-name')[0].text.strip()
        except IndexError:
            title = 'Unknown Title'
            for t in ('title', 'h1', 'h2'):
                ele = soup.select(t)
                if ele and ele[0].text.strip():
                    title = ele[0].text.strip()
                    break
        try:
            author = soup.select('#js_name')[0].text.strip()
        except IndexError:
            author = 'Unknown Author'

        content: List[Node] = list()
        content_tags = soup.select('#js_content')
        if not content_tags:
            if res.status_code != 200:
                raise NoPage(f'WeChat refused (HTTP {res.status_code})')
            if 'captcha' in res.url or '环境异常' in soup.text:
                raise NoPage('WeChat refused (verification page)')
            raise NoPage('page not understood (#js_content is missing)')
        for tag in content_tags:
            content.append(self.tag2node(tag))
        if soup.select('#js_share_content'):
            content = self.shared(soup)

        return {'title': title, 'author': author, 'content': content}


if __name__ == '__main__':
    ACCESS_TOKEN = ''
    tg = Telegraph(ACCESS_TOKEN, '')
    page = tg.process_url('')
    print(tg.publish(page['title'], page['author'], page['content']))
