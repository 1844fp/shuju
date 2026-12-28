import unittest
from infrastructure.ai_publisher import check_page


class PublisherTest(unittest.TestCase):
    def test_notice_and_metadata(self):
        review = dict(doi="10.1/example", publisher_title="Example",license_url="https://example.org/license")
        html = '<meta name="citation_doi" content="10.1/example"><meta name="citation_title" content="Example"><a href="https://example.org/license/">License</a>'
        check_page(html,review)
        for changed in (html+"Correction", html.replace('10.1/example','other'), html.replace('/license/','/new/'),html.replace('Example','Changed')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                check_page(changed,review)

    def test_plos_article_and_notice(self):
        from infrastructure.ai_publisher import check_plos_xml
        review = dict(doi="10.1371/example",publisher_title="Example",publisher_license_statement="Attribution")
        xml = '<article><front><article-meta><article-id pub-id-type="doi">10.1371/example</article-id><title-group><article-title>Example</article-title></title-group><permissions><license><license-p>Attribution</license-p></license></permissions></article-meta></front></article>'
        check_plos_xml(xml,review)
        for changed in (xml.replace("</article-meta>",'<related-article related-article-type="retraction"/></article-meta>'),xml.replace("Attribution","Other"),xml.replace("10.1371/example","10.1/other")):
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                check_plos_xml(changed,review)
