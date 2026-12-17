"""Write site/feed.xml: Wikipedia's Current Events, one item per day, 7 days late."""
import json
from datetime import UTC, datetime, time, timedelta
from email.utils import format_datetime
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from time import sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

DELAY = timedelta(days=7)
ITEMS = 14  # Rebuilt from scratch each run, so a failed run is made up for by the next one.
WIKIPEDIA = 'https://en.wikipedia.org'
VOID_TAGS = {'br', 'hr', 'img', 'wbr'}
LIST_TAGS = {'ul', 'ol'}


class Content(HTMLParser):
    """Collect the inside of each day's content div, with absolute links and no styling.

    Wikipedia nests news under topics ("Middle Eastern crisis" > "2026 Iran war" > the news).
    The lists are flattened to just the news: a topic is a list item with a nested list and no source.
    """

    def __init__(self):
        super().__init__()
        self.days = []
        self.depth = 0  # Nesting of divs, where 0 is outside the content div.
        self.in_style = False
        self.items = []  # Text so far of each open list item, outermost first.

    def write(self, text):
        if self.items:
            self.items[-1] += text
        else:
            self.days[-1] += text

    @staticmethod
    def has_source(text):
        return text.count('href="') > text.count(f'href="{WIKIPEDIA}/')

    def end_item(self):
        """Write the innermost open list item to the day, if it has any text left."""
        if self.items[-1].strip():
            self.days[-1] += f'<li>{self.items[-1].strip()}</li>\n'
        self.items[-1] = ''

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if not self.depth:
            if tag == 'div' and 'current-events-content' in (attrs.get('class') or '').split():
                self.depth = 1
                self.days.append('')
            return
        if tag == 'div':
            self.depth += 1
        if tag == 'style':
            self.in_style = True
            return
        if tag == 'li':
            self.items.append('')
            return
        if tag in LIST_TAGS and self.items:
            if not self.has_source(self.items[-1]):
                self.items[-1] = ''
            self.end_item()
            return
        kept = ''.join(
            f' {name}="{escape(urljoin(WIKIPEDIA, attrs[name]) if name != "alt" else attrs[name])}"'
            for name in ('href', 'src', 'alt')
            if attrs.get(name)
        )
        self.write(f'<{tag}{kept}>')

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == 'style':
            self.in_style = False
            return
        if tag == 'div':
            self.depth -= 1
            if not self.depth:
                return
        if tag == 'li' and self.items:
            self.end_item()
            self.items.pop()
            return
        if tag in LIST_TAGS and self.items:
            return
        if tag not in VOID_TAGS:
            self.write(f'</{tag}>')

    def handle_data(self, data):
        if self.depth and not self.in_style:
            self.write(escape(data, quote=False))


def request_json(params):
    request = Request(
        f'{WIKIPEDIA}/w/api.php',
        data=urlencode(params).encode(),
        headers={'User-Agent': 'slow-news-feed/1.0 (RSS generator)'},
    )
    for attempts_left in reversed(range(5)):
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as e:
            if e.code not in (429, 503) or not attempts_left:
                raise
            retry_after = e.headers.get('Retry-After', '')
            sleep(min(int(retry_after) if retry_after.isdigit() else 30, 60))


def fetch(pages):
    """Render all pages in one request: anonymous clients only get 10 requests per minute."""
    data = request_json({
        'action': 'parse', 'text': '\n'.join(f'{{{{{page}}}}}' for page in pages), 'contentmodel': 'wikitext',
        'prop': 'text', 'disableeditsection': 1, 'format': 'json', 'formatversion': 2,
    })
    if 'error' in data:
        raise RuntimeError(data['error']['info'])
    parser = Content()
    parser.feed(data['parse']['text'])
    parser.close()
    days = [day.strip() for day in parser.days]
    if len(days) != len(pages) or not all(days):
        raise RuntimeError(f'Expected {len(pages)} days with content, got {[len(day) for day in days]} characters')
    return days


def add(parent, tag, text):
    ET.SubElement(parent, tag).text = text


def build(today):
    rss = ET.Element('rss', version='2.0')
    channel = ET.SubElement(rss, 'channel')
    add(channel, 'title', 'Slow news')
    add(channel, 'link', f'{WIKIPEDIA}/wiki/Portal:Current_events')
    add(channel, 'description', f"Wikipedia's Current Events, {DELAY.days} days late.")
    add(channel, 'language', 'en')
    add(channel, 'copyright', 'Wikipedia contributors, CC BY-SA 4.0')
    days = [today - DELAY - timedelta(days=i) for i in range(ITEMS)]
    pages = [f'Portal:Current events/{day.year} {day:%B} {day.day}' for day in days]
    for day, page, content in zip(days, pages, fetch(pages), strict=True):
        url = f'{WIKIPEDIA}/wiki/{page.replace(" ", "_")}'
        item = ET.SubElement(channel, 'item')
        add(item, 'title', f'{day:%A, %B} {day.day}, {day.year}')
        add(item, 'link', url)
        add(item, 'guid', url)
        add(item, 'pubDate', format_datetime(datetime.combine(day + DELAY, time(), UTC)))
        add(item, 'description', content)
    return ET.ElementTree(rss)


if __name__ == '__main__':
    path = Path(__file__).parent / 'site' / 'feed.xml'
    build(datetime.now(UTC).date()).write(path, encoding='utf-8', xml_declaration=True)
