import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import update

MANNING = 'Manning double steers Southampton past Cardiff'
SERVAIS = 'Servais double steers Millwall past Wolves'
S_URL = 'https://www.skysports.com/football/southampton-vs-cardiff-city/report/560793'
M_URL = 'https://www.skysports.com/football/millwall-vs-wolves/report/560791'
S_TEXT = 'Ryan Manning scored twice as Southampton defeated Cardiff 2-1 in the Championship.'
M_TEXT = 'Mathis Servais scored twice as Millwall defeated Wolves 2-0 in the Championship.'

def item(title, summary, url, category, priority=100, publisher='Sky Sports'):
    return {'title':title, 'summary':summary, 'category':category, 'source_priority':priority,
            'published_at':'2027-01-01T17:00:00+00:00', 'sources':[{'name':publisher,'url':url}],
            'image':'https://example.test/'+url.rsplit('/',1)[-1]+'.jpg'}

class NewsIdentityTests(unittest.TestCase):
    def test_report_pair_no_merge(self):
        a=item(MANNING,S_TEXT,S_URL,['Football'],110)
        b=item(SERVAIS,M_TEXT,M_URL,['Premier League'],100)
        self.assertFalse(update.same_story(a,b))
        merged=update.merge_stories([a,b]);self.assertEqual(len(merged),2)
        for row in merged:
            self.assertEqual(row['summary'], S_TEXT if row['title']==MANNING else M_TEXT)
            self.assertEqual(row['main_source']['url'], S_URL if row['title']==MANNING else M_URL)
    def test_cross_publisher_stock_word_collision(self):
        self.assertFalse(update.same_story(item(MANNING,S_TEXT,S_URL,[]),item(SERVAIS,M_TEXT,M_URL,[],publisher='BBC Sport')))
    def test_same_url_same_story(self):
        a=item(MANNING,S_TEXT,S_URL,['Football']);b=dict(a)
        self.assertTrue(update.same_story(a,b))
    def test_source_bundle(self):
        # Primary URL has higher source ranking than the first collected item.
        a=item(MANNING,'Manning scored twice for Southampton on New Year’s Day.',S_URL,['Football'],130,'Sky Sports')
        b=item(MANNING,S_TEXT,'https://bbc.test/a',['Championship'],100,'BBC Sport')
        grouped=update.merge_stories([a,b]);self.assertEqual(len(grouped),1)
        row=grouped[0];primary=b if row['main_source']['name']=='BBC Sport' else a
        for k in ['title','summary','image','category']:
            self.assertEqual(row[k],primary[k])
    def test_unrelated_excerpt_rejected(self):
        self.assertFalse(update.relevant_excerpt(M_TEXT,MANNING))
        self.assertEqual(update.rss_only_summary(MANNING,M_TEXT),'')
        self.assertEqual(update.article_meta_description({'og:description':M_TEXT},MANNING),'')
        self.assertTrue(update.relevant_excerpt(S_TEXT,MANNING))
    def test_source_competition_beats_title_guess(self):
        page=b'<meta property="og:title" content="Southampton 2-1 Cardiff: Ryan Manning scores twice"><meta name="description" content="Sky Bet Championship match: Southampton beat Cardiff 2-1"><meta property="og:description" content="Ryan Manning was the match winner as Southampton defeated Cardiff 2-1 at St Marys."><meta property="og:image" content="https://example.test/manning.jpg">'
        a=item(MANNING,M_TEXT,S_URL,['Premier League','Football'])
        with patch.object(update,'fetch',return_value=page):update.enrich_summary(a)
        self.assertEqual(a['category'],['Championship']);self.assertIn('Southampton',a['summary']);self.assertNotIn('Millwall',a['summary'])
    def test_redirected_unrelated_page_no_image(self):
        page=b'<meta property="og:title" content="Servais double steers Millwall past Wolves"><meta property="og:image" content="https://example.test/wrong.jpg">'
        with patch.object(update,'fetch',return_value=page):self.assertEqual(update.extract_article_metadata(S_URL,MANNING),('',''))
    def test_season_membership_and_stale_fail_closed(self):
        now=dt.datetime(2027,1,1,23,tzinfo=dt.timezone.utc)
        teams=[{'team_name':t+' FC'} for t in ['Liverpool','Arsenal','Chelsea','Bournemouth','Coventry City','Crystal Palace','Everton','Fulham','Ipswich Town','Leeds United','Brentford','Hull City','Aston Villa','Newcastle United','Brighton & Hove Albion','Tottenham Hotspur','Manchester United','Manchester City','Nottingham Forest','Sunderland']]
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'matches.json';p.write_text(json.dumps({'updated_at':now.isoformat(),'leagues':{'Premier League':{'table':teams}}}))
            with patch.object(update,'ROOT',Path(root)),patch.object(update,'NOW',now):
                update.premier_league_names.cache_clear()
                for name in ['Liverpool','Man Utd','Coventry City','Arsenal']:self.assertIn('Premier League',update.categories(name+' news'))
                for name in ['Wolves','West Ham','Southampton','Cardiff']:self.assertNotIn('Premier League',update.categories(name+' news'))
                p.write_text(json.dumps({'updated_at':'2026-01-01T00:00:00Z','leagues':{'Premier League':{'table':teams}}}));update.premier_league_names.cache_clear();self.assertNotIn('Premier League',update.categories('Liverpool news'));self.assertIn('Premier League',update.categories('Premier League news'))
        update.premier_league_names.cache_clear()
    def test_wrong_league_override(self):
        self.assertEqual(update.match_report_categories(['Premier League','Sverige'],SERVAIS,M_TEXT,M_URL),['Championship','Sverige'])
        self.assertEqual(update.match_report_categories(['Premier League'],MANNING,M_TEXT,S_URL),['Premier League'])
        self.assertEqual(update.match_report_categories(['Premier League'],'Liverpool signs player','Liverpool signs a Championship player','https://example.test/transfer'),['Premier League'])

if __name__=='__main__':unittest.main()
