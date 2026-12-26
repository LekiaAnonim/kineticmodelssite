"""
The species list of a job page (its candidates and votes) and its Species identifications list
come a page at a time.

Both lists used to show every species at once. With the local copy of the database (Dec 2026)
the page of CombFlame2013/17-Malewicki, 2,028 species, was 10.8 MB of HTML and n-Heptane, 628
species, 3.3 MB, and the browser hung on them. The server was not the slow part (17 queries, under
1.5 s), so the lists are paged on the server, 50 species and 100 identifications at a time, with
a search and a status filter that stay in the page links.
"""
import os
import tempfile

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from importer_dashboard.models import (CandidateSpecies, ClusterJob, ImportJobConfig, ImportJobStatus, Species,
                                       ThermoMatch, Vote, VoteCandidate, VotingReaction)
from importer_dashboard.views import IDENTIFIED_PER_PAGE, SPECIES_PER_PAGE


def make_species(job, count, status_of=lambda n: 'unidentified', with_votes=True):
    """`count` species S000, S001, ... with a candidate, a thermo match, a vote and a voting reaction each."""
    now = timezone.now()
    species = Species.objects.bulk_create([
        Species(job=job, chemkin_label=f'S{n:03d}', formula='CH4' if n % 2 else 'C2H6',
                identification_status=status_of(n), smiles='C' if n % 2 else 'CC',
                confirmed_at=now if status_of(n) == 'confirmed' else None)
        for n in range(count)
    ])
    if with_votes:
        candidates = CandidateSpecies.objects.bulk_create([
            CandidateSpecies(species=s, rmg_label=f'R{s.pk}', smiles=s.smiles) for s in species])
        ThermoMatch.objects.bulk_create([
            ThermoMatch(species=s, candidate=c, library_name='GRI', library_species_name=s.chemkin_label)
            for s, c in zip(species, candidates)])
        Vote.objects.bulk_create([
            Vote(species=s, candidate=c, chemkin_reaction='A+B=C+D', rmg_reaction='A+B<=>C+D')
            for s, c in zip(species, candidates)])
        vote_candidates = VoteCandidate.objects.bulk_create([
            VoteCandidate(species=s, rmg_index=1, smiles=s.smiles, vote_count=1) for s in species])
        VotingReaction.objects.bulk_create([
            VotingReaction(candidate=vc, chemkin_reaction='A+B=C+D', rmg_reaction='A+B<=>C+D')
            for vc in vote_candidates])
    return species


class SpeciesPagingTestCase(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        override = override_settings(RMG_MODELS_PATH=self.tmp.name, IMPORTER_MODE='local',
                                     IMPORTER_WORKSPACES=False, IMPORTER_EVIDENCE_INDEX='')
        override.enable()
        self.addCleanup(override.disable)
        self.config = ImportJobConfig.objects.create(name='default', is_default=True)
        self.job = ClusterJob.objects.create(name='Big', config=self.config, status=ImportJobStatus.COMPLETED)
        # 120 species; every third one confirmed
        make_species(self.job, 120, status_of=lambda n: 'confirmed' if n % 3 == 0 else 'unidentified')
        self.url = reverse('importer_dashboard:job_detail', args=[self.job.id])

    def labels(self, response):
        return [species.chemkin_label for species in response.context['species_page']]


class SpeciesListPagingTests(SpeciesPagingTestCase):
    def test_the_list_shows_one_page_of_species(self):
        response = self.client.get(self.url)
        self.assertEqual(SPECIES_PER_PAGE, 50)
        self.assertEqual(self.labels(response), [f'S{n:03d}' for n in range(50)])
        self.assertContains(response, 'class="im-species"', count=50)
        self.assertContains(response, 'Species 1 to 50 of 120, by Chemkin label')
        self.assertContains(response, 'href="?page=2#im-species-title"')
        # The counts are of all the job's species, not the page
        self.assertEqual(response.context['stats']['total_species'], 120)
        self.assertEqual(response.context['stats']['identified_species'], 40)
        self.assertEqual(response.context['stats']['total_candidates'], 120)
        self.assertEqual(response.context['stats']['total_votes'], 120)

    def test_the_last_page(self):
        response = self.client.get(self.url + '?page=3')
        self.assertEqual(self.labels(response), [f'S{n:03d}' for n in range(100, 120)])
        self.assertContains(response, 'Species 101 to 120 of 120')

    def test_a_page_past_the_end_shows_the_last_page(self):
        for page in ('99', 'x'):
            with self.subTest(page=page):
                response = self.client.get(self.url + f'?page={page}')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(len(self.labels(response)), 20 if page == '99' else 50)

    def test_the_search_and_the_status_filter_stay_in_the_page_links(self):
        # Odd species are CH4 and every third is confirmed: CH4 and confirmed are 3, 9, 15, ... (20)
        response = self.client.get(self.url + '?q=ch4&status=confirmed')
        self.assertEqual(self.labels(response), [f'S{n:03d}' for n in range(3, 120, 6)])
        self.assertContains(response, 'that match')
        response = self.client.get(self.url + '?q=C&status=unidentified')
        self.assertEqual(response.context['species_page'].paginator.count, 80)
        self.assertContains(response, 'href="?q=C&amp;status=unidentified&amp;page=2#im-species-title"')
        response = self.client.get(self.url + '?q=C&status=unidentified&page=2')
        self.assertEqual(len(self.labels(response)), 30)
        # The filter shows the number of species of each status
        self.assertContains(response, 'Confirmed (40)')
        self.assertContains(response, 'Unidentified (80)')

    def test_a_search_that_matches_nothing(self):
        response = self.client.get(self.url + '?q=N2O')
        self.assertEqual(self.labels(response), [])
        self.assertContains(response, 'No species match “N2O”')
        self.assertContains(response, 'Clear')

    def test_an_unknown_status_is_ignored(self):
        response = self.client.get(self.url + '?status=nonsense')
        self.assertEqual(response.context['species_page'].paginator.count, 120)

    def test_the_votes_of_a_species_are_on_its_page(self):
        response = self.client.get(self.url + '?page=2')
        self.assertContains(response, 'Reaction votes (1)', count=50)
        self.assertContains(response, 'Vote candidates (1)', count=50)
        self.assertContains(response, 'Thermo library matches (1)', count=50)


class QueryCountTests(SpeciesPagingTestCase):
    def queries(self, job):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('importer_dashboard:job_detail', args=[job.id]))
        self.assertEqual(response.status_code, 200)
        return len(queries)

    def test_the_number_of_queries_does_not_grow_with_the_species(self):
        # No N+1: the candidates, votes, vote candidates with their reactions and thermo matches
        # of a page are read in one query each, whatever the number of species
        small = ClusterJob.objects.create(name='Small', config=self.config, status=ImportJobStatus.COMPLETED)
        make_species(small, 3, status_of=lambda n: 'confirmed')
        self.queries(small)  # the first request of a test reads things such as the session once
        self.assertEqual(self.queries(small), self.queries(self.job))


class IdentificationsPagingTests(SpeciesPagingTestCase):
    def setUp(self):
        super().setUp()
        self.wide = ClusterJob.objects.create(name='Wide', config=self.config, status=ImportJobStatus.COMPLETED)
        make_species(self.wide, 230, status_of=lambda n: 'confirmed', with_votes=False)
        self.wide_url = reverse('importer_dashboard:job_detail', args=[self.wide.id])

    def test_the_identifications_list_shows_one_page(self):
        response = self.client.get(self.wide_url)
        self.assertEqual(IDENTIFIED_PER_PAGE, 100)
        self.assertEqual(len(response.context['identified_page'].object_list), 100)
        self.assertEqual(response.context['identified_page'].paginator.count, 230)
        response = self.client.get(self.wide_url + '?identified_page=3')
        self.assertEqual(len(response.context['identified_page'].object_list), 30)

    def test_each_list_keeps_the_place_of_the_other(self):
        response = self.client.get(self.wide_url + '?page=2&identified_page=3')
        self.assertContains(response, 'href="?identified_page=3&amp;page=3#im-species-title"')
        self.assertContains(response, 'href="?page=2&amp;identified_page=2#im-identified-title"')
