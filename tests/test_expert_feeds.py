import datetime as dt
import unittest
from unittest.mock import patch

import update


class OriginalExpertTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)
        self.cutoff = self.now - dt.timedelta(days=7)
        self.time = patch.object(update, "NOW", self.now)
        self.time.start()
        self.addCleanup(self.time.stop)

    def test_podcast_requires_credit_not_merely_mention(self):
        sample = b"""<rss><channel>
        <item><title>Ornstein: original podcast</title>
          <link>https://shows.acast.com/the-athletic-fc-podcast/episodes/original</link>
          <pubDate>Tue, 01 Dec 2026 11:00:00 GMT</pubDate>
          <description><![CDATA[<p>Panelists: David Ornstein, Other Name</p>]]></description>
        </item>
        <item><title>David Ornstein in the headlines</title>
          <link>https://shows.acast.com/the-athletic-fc-podcast/episodes/mention</link>
          <pubDate>Tue, 01 Dec 2026 11:00:00 GMT</pubDate>
          <description><![CDATA[<p>We mention David Ornstein.</p><p>Guests: Other Name</p>]]></description>
        </item>
        <item><title>Two guests</title>
          <link>https://shows.acast.com/the-athletic-fc-podcast/episodes/guests</link>
          <pubDate>Tue, 01 Dec 2026 11:00:00 GMT</pubDate>
          <description><![CDATA[<p>Featuring: James Pearce &amp; Sam Lee</p>]]></description>
        </item>
        </channel></rss>"""
        actual = update.parse_expert_feed(sample, "athletic_podcast", self.cutoff)
        self.assertEqual([x["experts"] for x in actual], [["David Ornstein"], ["James Pearce", "Sam Lee"]])
        self.assertTrue(all(x["content_format"] == "podcast" and not x["confirmed_by"] for x in actual))

    def test_youtube_channels_and_published_time(self):
        c = update.ROMANO_CHANNEL_ID
        as_entry = lambda channel, video, day: f"""<entry><yt:channelId>{channel}</yt:channelId>
          <yt:videoId>{video}</yt:videoId><title>Transfer update</title>
          <published>2026-12-{day}T08:00:00Z</published></entry>"""
        feed = f"""<feed xmlns="{update.ATOM[1:-1]}" xmlns:yt="{update.YOUTUBE[1:-1]}">
          <yt:channelId>{c[2:]}</yt:channelId>{as_entry(c,'abcdefghi_1','05')}
          {as_entry('different','abcdefghi_2','04')}{as_entry(c,'abcdefghi_3','07')}
          {as_entry(c,'broken','05')}</feed>""".encode()
        out = update.parse_expert_feed(feed, "romano_youtube", self.cutoff)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["main_source"]["url"], "https://www.youtube.com/watch?v=abcdefghi_1")
        self.assertEqual(out[0]["experts"], ["Fabrizio Romano"])

    def test_broken_endpoint_does_not_abort_news(self):
        with patch.object(update, "fetch", side_effect=TimeoutError):
            self.assertEqual(update.load_original_experts([{"type": "athletic_podcast", "url": "https://example.test/"}], self.cutoff), [])
