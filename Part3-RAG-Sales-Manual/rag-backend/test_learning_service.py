import unittest

import learning_service as ls


def gem(gem_id, name, world="PowerVM", doc_id=None, text="gem text"):
    return {'_id': doc_id or gem_id, '_source': {'text': text, 'metadata': {
        'doc_type': 'learning_gem', 'gem_id': gem_id, 'gem_name': name, 'world_name': world,
        'source': f'https://learn.example/world/{world.lower()}'}}}


def letter(ad, section, doc_id=None, text="letter text"):
    return {'_id': doc_id or f'{ad}-{section}', '_source': {'text': text, 'metadata': {
        'doc_type': 'announcement', 'announcement_id': ad, 'section_path': section,
        'server_name': f'Letter {ad}', 'source': f'https://ibm.example/{ad}'}}}


class FakeIndices:
    def __init__(self, exists=True):
        self._exists = exists

    def exists(self, index):
        return self._exists


class FakeClient:
    """Returns canned hits per index; records the searches."""
    def __init__(self, learning=(), letters=(), exists=True):
        self.indices = FakeIndices(exists)
        self.learning, self.letters = list(learning), list(letters)
        self.searches = []

    def search(self, index, body, params=None):
        self.searches.append((index, body))
        return {'hits': {'hits': self.letters if index == 'rag_*' else self.learning}}


class FakeEmbeddings:
    def embed_query(self, q):
        return [0.0]


class FakeReranker:
    """Ranks by the order given, optionally with a preferred id first."""
    def __init__(self, first=None):
        self.first = first

    def rerank(self, query, docs, top_k=5):
        docs = sorted(docs, key=lambda d: d['hit']['_id'] != self.first)
        return docs[:top_k]


class AnnouncementCandidatesTest(unittest.TestCase):
    def test_same_letter_section_from_several_family_indexes_is_kept_once(self):
        hits = [letter('AD26-1', 'Overview', doc_id='a'), letter('AD26-1', 'Overview', doc_id='b'),
                letter('AD26-1', 'Pricing', doc_id='c')]
        out = ls.announcement_candidates(FakeClient(letters=hits), FakeEmbeddings(), 'q', k=5)
        self.assertEqual([h['_id'] for h in out], ['a', 'c'])

    def test_search_is_restricted_to_announcements_across_all_indexes(self):
        client = FakeClient(letters=[letter('AD26-1', 'x')])
        ls.announcement_candidates(client, FakeEmbeddings(), 'q')
        index, body = client.searches[0]
        self.assertEqual(index, 'rag_*')
        self.assertIn('announcement', str(body))


class SelectContextTest(unittest.TestCase):
    def test_a_gem_is_always_kept_when_there_is_one(self):
        gems = [gem('g1', 'One')]
        letters = [letter('AD1', 's%d' % i) for i in range(6)]
        out = ls.select_context('q', gems, letters, FakeReranker(first='AD1-s0'), top_k=3)
        self.assertEqual(len(out), 3)
        self.assertTrue(any(h['_source']['metadata']['doc_type'] == 'learning_gem' for h in out))

    def test_empty_pool(self):
        self.assertEqual(ls.select_context('q', [], [], FakeReranker()), [])


class LinksTest(unittest.TestCase):
    def test_one_link_per_gem_with_world_url(self):
        hits = [gem('g1', 'One', doc_id='a'), gem('g1', 'One', doc_id='b'), gem('g2', 'Two'), letter('AD1', 's')]
        links = ls.learning_links(hits)
        self.assertEqual([l['title'] for l in links], ['One', 'Two'])
        self.assertTrue(links[0]['url'].startswith('https://learn.example/world/'))

    def test_announcement_links_one_per_letter(self):
        hits = [letter('AD1', 'a'), letter('AD1', 'b'), letter('AD2', 'a'), gem('g1', 'One')]
        self.assertEqual([l['url'] for l in ls.announcement_links(hits)], ['https://ibm.example/AD1', 'https://ibm.example/AD2'])


class ScoredReranker(FakeReranker):
    def __init__(self, score):
        super().__init__()
        self.score = score

    def rerank_with_scores(self, query, docs):
        return [(d, self.score) for d in docs]


class RelevanceFloorTest(unittest.TestCase):
    def ask(self, score, min_score=None):
        return ls.answer('q', None, FakeClient(learning=[gem('g1', 'One')]), FakeEmbeddings(), ScoredReranker(score),
                         lambda p, t: 'ok', lambda a, p: None, 'rag_x', min_score=min_score)

    def test_off_topic_question_is_not_answered(self):
        self.assertIsNone(self.ask(-10.0))

    def test_on_topic_question_is_answered(self):
        self.assertEqual(self.ask(3.0)['content'], 'ok')

    def test_stricter_floor_for_questions_that_name_a_product(self):
        self.assertIsNone(self.ask(-1.0, min_score=0))
        self.assertIsNotNone(self.ask(1.0, min_score=0))


class AnswerTest(unittest.TestCase):
    def run_answer(self, client, llm, guard=lambda a, p: None, rewrite=None):
        return ls.answer('Why is PowerVM different?', rewrite, client, FakeEmbeddings(), FakeReranker(),
                         llm, guard, 'rag_x')

    def test_none_when_the_learning_index_is_missing(self):
        self.assertIsNone(self.run_answer(FakeClient(exists=False), lambda p, t: 'x'))

    def test_none_when_nothing_is_retrieved(self):
        self.assertIsNone(self.run_answer(FakeClient(), lambda p, t: 'x'))

    def test_answer_with_links_and_labelled_sources_in_the_prompt(self):
        prompts = []

        def llm(p, t):
            prompts.append(p)
            return 'It is built into the hypervisor.'
        res = self.run_answer(FakeClient(learning=[gem('g1', 'One')], letters=[letter('AD1', 's')]), llm)
        self.assertEqual(res['content'], 'It is built into the hypervisor.')
        self.assertEqual(res['learning_links'][0]['title'], 'One')
        self.assertEqual(res['announcement_links'][0]['title'], 'AD1 - Letter AD1')
        self.assertIn('IBM Power Learning note', prompts[0])
        self.assertIn('IBM announcement letter', prompts[0])

    def test_rejected_answer_is_retried_at_temperature_zero(self):
        temps = []

        def llm(p, t):
            temps.append(t)
            return 'garbled' if t else 'clean'
        res = self.run_answer(FakeClient(learning=[gem('g1', 'One')]), llm,
                              guard=lambda a, p: 'bad' if a == 'garbled' else None)
        self.assertEqual(res['content'], 'clean')
        self.assertEqual(temps, [0.1, 0])

    def test_two_rejections_show_the_passage_instead(self):
        res = self.run_answer(FakeClient(learning=[gem('g1', 'One', text='THE PASSAGE')]), lambda p, t: 'junk',
                              guard=lambda a, p: 'bad')
        self.assertIn('unreliable', res['content'])
        self.assertIn('THE PASSAGE', res['content'])

    def test_llm_failure_falls_back_to_the_passage(self):
        res = self.run_answer(FakeClient(learning=[gem('g1', 'One', text='THE PASSAGE')]), lambda p, t: None)
        self.assertEqual(res['content'], 'THE PASSAGE')

    def test_rewrite_is_searched_too(self):
        client = FakeClient(learning=[gem('g1', 'One')])
        self.run_answer(client, lambda p, t: 'ok', rewrite='hypervisor virtualisation firmware')
        learning_searches = [b for i, b in client.searches if i == 'rag_x']
        self.assertEqual(len(learning_searches), 2)


if __name__ == '__main__':
    unittest.main()
