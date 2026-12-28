"""Check the JOSS publication page, in addition to Crossref update relationships."""
from html.parser import HTMLParser
import re
from urllib.request import urlopen
from urllib.parse import urlsplit


class Publication(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.links = set()
        self.words = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag in {"script", "style"}:
            self.hidden += 1
        if tag == "meta":
            self.meta[fields.get("name")] = fields.get("content", "")
        if tag == "a":
            self.links.add(fields.get("href","").rstrip("/"))

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0,self.hidden-1)

    def handle_data(self, data):
        if not self.hidden:
            self.words.append(data)


def check_page(html, review):
    page = Publication()
    page.feed(html)
    if page.meta.get("citation_doi","").casefold() != review["doi"].casefold():
        raise ValueError("publisher DOI mismatch")
    if page.meta.get("citation_title") != review["publisher_title"]:
        raise ValueError("publisher title changed")
    if review["license_url"].rstrip("/") not in page.links:
        raise ValueError("publisher license link changed")
    if re.search(r"\b(retract(?:ed|ion)|corrigendum|erratum|correction|expression of concern)\b",
                 " ".join(page.words), re.I):
        raise ValueError("publisher page requires notice review")


def check_plos_xml(raw, review):
    from xml.etree import ElementTree
    article = ElementTree.fromstring(raw)
    meta = article.find("./front/article-meta")
    if article.tag != "article" or meta is None:
        raise ValueError("missing PLOS article metadata")
    doi = meta.findtext("article-id[@pub-id-type='doi']")
    title = "".join(meta.findtext("title-group/article-title", "").split())
    license_text = " ".join(meta.findtext("permissions/license/license-p", "").split())
    if doi != review["doi"] or title != "".join(review["publisher_title"].split()):
        raise ValueError("PLOS article identity changed")
    if license_text != review["publisher_license_statement"]:
        raise ValueError("PLOS license changed")
    notices = {"correction", "retraction", "expression-of-concern", "corrected-article", "retracted-article"}
    if article.get("article-type") in notices or any(
        el.get("related-article-type") in notices for el in meta.findall(".//related-article")
    ):
        raise ValueError("PLOS article requires notice review")



def check_publisher(review):
    url = "https://joss.theoj.org/papers/"+review["doi"]
    plos = re.fullmatch(r"10\.1371/journal\.pcbi\.[0-9]+",review["doi"])
    if plos:
        url = "https://journals.plos.org/ploscompbiol/article?id="+review["doi"]
    if review["source_url"] != url:
        raise ValueError("publisher adapter unavailable for source")
    if plos:
        url = url.replace("/article?", "/article/file?")+"&type=manuscript"
    with urlopen(url,timeout=20) as response:
        destination = urlsplit(response.geturl())
        official_file = (plos and destination.scheme == "https" and destination.netloc ==
                         "corpus-prod.f505aadad1e46610c8f8563037eb3c4b.r2.cloudflarestorage.com" and
                         destination.path.startswith("/"+review["doi"]+"/") and destination.path.endswith(".xml"))
        if response.geturl() != url and not official_file:
            raise ValueError("publisher redirected")
        raw = response.read(2_000_001)
    if len(raw)>2_000_000:
        raise ValueError("publisher page exceeds limit")
    if plos:
        check_plos_xml(raw,review)
    else:
        check_page(raw.decode("utf-8"),review)
