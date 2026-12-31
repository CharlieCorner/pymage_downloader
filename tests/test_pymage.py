import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import requests

from api.imgur.imgur_api import ImgurAPI
from downloaders.downloader import Downloader
from exceptions.pymage_exceptions import NotAbleToDownloadException
from models.image import ImgurImage
from parsers.direct_parser import DirectFile
from parsers.imgur_parser import ImgurAPIParser, ImgurHTMLParser
from parsers.parser_factory import ParserFactory
from utils.utils import download_images, limit_file_name, tidy_up_url


class TestParsers(unittest.TestCase):
    def test_normalizes_url_before_extracting_file_name(self):
        self.assertEqual(tidy_up_url("//example.org/a.png/?size=2"),
                         "https://example.org/a.png")

    def test_truncation_keeps_the_extension(self):
        self.assertEqual(limit_file_name("landscape.jpeg", 9), "land.jpeg")
        self.assertEqual(limit_file_name("land.jpeg", 9), "land.jpeg")

    def test_direct_files_take_precedence_over_the_host(self):
        for ext in ("jpeg", "jpg", "png", "gif", "webm", "mp4"):
            with self.subTest(extension=ext):
                url = "https://i.imgur.com/item.{}?size=2".format(ext)
                self.assertIsInstance(ParserFactory.get_parser(url), DirectFile)

    def test_selects_html_only_when_requested(self):
        url = "https://imgur.com/a/example"
        self.assertIsInstance(ParserFactory.get_parser(url), ImgurAPIParser)
        args = Namespace(should_parse_imgur_html=True)
        self.assertIsInstance(ParserFactory.get_parser(url, args), ImgurHTMLParser)

    def test_missing_and_unsupported_urls(self):
        with self.assertRaises(ValueError):
            ParserFactory.get_parser("")
        with self.assertLogs("parsers.parser_factory", level="WARNING"):
            self.assertIsNone(ParserFactory.get_parser("https://example.org/page"))

    @patch.object(ImgurAPI, "get")
    def test_gifv_uses_mp4_without_an_api_request(self, get):
        post = SimpleNamespace(url="https://i.imgur.com/item.gifv?size=2",
                               subreddit=SimpleNamespace(display_name="test"),
                               domain="i.imgur.com", id="post", created=0)
        parser = ParserFactory.get_parser(post.url)
        image, = parser.get_images(post)
        self.assertEqual(image.url, "https://i.imgur.com/item.mp4")
        self.assertEqual(image.image_file, "item.mp4")
        self.assertEqual(image.post_id, "post")
        get.assert_not_called()

    @patch.object(ImgurAPI, "get", return_value={"success": False})
    def test_failed_album_lookup_is_a_download_error(self, get):
        with self.assertRaises(NotAbleToDownloadException):
            ImgurAPI.get_image_urls("https://imgur.com/a/example")


class TestDownloads(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    @patch("models.image.datetime")
    @patch("utils.utils.requests.get")
    @patch.object(ImgurAPI, "get")
    def test_album_skips_existing_files_unless_overwriting(self, api_get, get, clock):
        clock.datetime.now.return_value = datetime(2020, 1, 2)
        first = "https://i.imgur.com/one.jpg"
        second = "https://i.imgur.com/two.jpg"
        api_get.return_value = {"success": True,
                                "data": [{"link": first}, {"link": second}]}
        response = get.return_value.__enter__.return_value
        response.ok = True
        response.iter_content.side_effect = [[b"part1", b"part2"], [b"one"], [b"two"]]
        existing = self.folder / ImgurImage(first, "one.jpg").local_file_name
        existing.write_bytes(b"original")

        args = Namespace(url="https://imgur.com/a/example",
                         folder=str(self.folder), should_overwrite=False)
        downloader = Downloader("imgur*_%s.*")
        downloader.download(args)
        get.assert_called_once_with(second)
        self.assertEqual(existing.read_bytes(), b"original")
        other, = set(self.folder.iterdir()) - {existing}
        self.assertEqual(other.read_bytes(), b"part1part2")

        args.should_overwrite = True
        get.reset_mock()
        downloader.download(args)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(existing.read_bytes(), b"one")
        self.assertEqual(other.read_bytes(), b"two")

    @patch("utils.utils.requests.get")
    def test_http_error_does_not_create_an_image(self, get):
        response = get.return_value.__enter__.return_value
        response.ok = False
        response.status_code = 404
        image = ImgurImage("https://example.org/a.jpg", "a.jpg")
        with self.assertRaisesRegex(NotAbleToDownloadException, "404"):
            download_images([image], str(self.folder))
        self.assertEqual(list(self.folder.iterdir()), [])

    @patch("utils.utils.requests.get", side_effect=requests.ConnectionError("offline"))
    def test_connection_failure_is_a_download_error(self, get):
        image = ImgurImage("https://example.org/a.jpg", "a.jpg")
        with self.assertLogs("utils.utils", level="ERROR"):
            with self.assertRaisesRegex(NotAbleToDownloadException, "offline"):
                download_images([image], str(self.folder))
        self.assertEqual(list(self.folder.iterdir()), [])
