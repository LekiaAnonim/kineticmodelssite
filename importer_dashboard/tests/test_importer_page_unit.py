"""
The way to a job's importer page, /importer/port/<port>/ (views.importer_page).

On pr.omethe.us (Dec 2026) the end of species identification showed nginx's 502 Bad Gateway
page. importChemkin.py calls cherrypy.engine.exit() when main() returns and then exits, so
nothing listens on the job's port any more, and nginx answers every request for
/importer/<port>/ with 502. Run locally, the importer's own lifecycle code logged "ENGINE HTTP
Server ... shut down" within a second of main() returning, and the port then refused connections.
The Importer now links to /importer/port/<port>/, and nginx sends its 502 answers there
(nginx/importer.conf), so the person sees a page of the site that tells how identification ended.
"""
import json
import os
import socket
import subprocess
import tempfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from importer_dashboard.models import ClusterJob, ImportJobConfig, ImportJobStatus
from importer_dashboard.views import importer_listening

PORT = 8123


class ImporterPageTestCase(TestCase):
    """A model folder and its job, which has had port 8123."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.models = os.path.join(self.tmp.name, 'RMG-models')
        self.folder = os.path.join(self.models, 'AramcoMech_1.3')
        os.makedirs(self.folder)
        self.write('import.sh', '#!/bin/bash\n$RMGpy/importChemkin.py --species m.dat --port 8123\n')
        override = override_settings(RMG_MODELS_PATH=self.models, IMPORTER_MODE='local',
                                     IMPORTER_WORKSPACES=False, IMPORTER_EVIDENCE_INDEX='')
        override.enable()
        self.addCleanup(override.disable)
        self.config = ImportJobConfig.objects.create(name='default', is_default=True)
        dead = subprocess.Popen(['true'])
        dead.wait()
        self.dead_pid = dead.pid
        self.job = ClusterJob.objects.create(name='AramcoMech_1.3', config=self.config, port=PORT,
                                             status=ImportJobStatus.AWAITING_INPUT, worker_pid=self.dead_pid)
        self.url = reverse('importer_dashboard:importer_page', args=[PORT])

    def write(self, name, text):
        with open(os.path.join(self.folder, name), 'w') as f:
            f.write(text)

    def get(self, query='', listening=False):
        """The page for the port, as if the importer's page did (or did not) accept connections."""
        with patch('importer_dashboard.views.importer_listening', return_value=listening):
            return self.client.get(self.url + query)

    def job_page_link(self):
        return reverse('importer_dashboard:job_detail', args=[self.job.id])


class IdentificationEndTests(ImporterPageTestCase):
    def test_the_end_of_identification_is_a_page_of_the_site(self):
        # The last confirmation is processed, main() returns and the importer exits. nginx sends
        # the next request for its port here, before the dashboard has seen the importer exit.
        self.write('importer_state.json', json.dumps({'state': 'finished', 'pid': self.dead_pid, 'port': PORT}))
        self.write('progress.json', json.dumps({'total': 253, 'confirmed': 253}))
        response = self.get('?ended=1')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'base.html')
        self.assertContains(response, 'Identification is complete')
        self.assertContains(response, '253 of 253 species are confirmed')
        self.assertContains(response, f'href="{self.job_page_link()}"')
        self.assertContains(response, 'Back to AramcoMech_1.3 in the Importer')
        # The page refreshed the job's status: the run is recorded as completed
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, ImportJobStatus.COMPLETED)

    def test_open_importer_after_the_end_does_not_go_to_the_port(self):
        # The job page still says Awaiting input; its Open importer link comes here first
        self.write('importer_state.json', json.dumps({'state': 'finished', 'pid': self.dead_pid}))
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Identification is complete')

    def test_a_completed_job_says_identification_is_complete(self):
        ClusterJob.objects.filter(pk=self.job.pk).update(status=ImportJobStatus.COMPLETED)
        response = self.get('?ended=1')
        self.assertContains(response, 'Identification is complete')
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_an_importer_still_saving_runs_in_the_background(self):
        # The importer runs but has closed its page (or not opened it yet)
        alive = subprocess.Popen(['sleep', '30'])
        self.addCleanup(alive.kill)
        self.write('importer_state.json', json.dumps({'state': 'processing', 'pid': alive.pid}))
        response = self.get('?ended=1', listening=False)
        self.assertContains(response, 'Identification is still running in the background')
        self.assertContains(response, f'href="{self.job_page_link()}"')
        # It checks again without ?ended, so the importer page opens by itself once it is up
        self.assertContains(response, f'<meta http-equiv="refresh" content="10; url={self.url}">', html=False)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, ImportJobStatus.AWAITING_INPUT)

    def test_an_importer_that_did_not_answer_is_not_opened_again_by_itself(self):
        # nginx timed out (504) on a busy importer that still listens: no redirect, so no loop
        alive = subprocess.Popen(['sleep', '30'])
        self.addCleanup(alive.kill)
        self.write('importer_state.json', json.dumps({'state': 'processing', 'pid': alive.pid}))
        response = self.get('?ended=1', listening=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'The importer page did not answer')
        self.assertContains(response, f'href="/importer/{PORT}/"')
        self.assertNotContains(response, 'http-equiv="refresh"')

    def test_a_failed_job_links_to_its_error_log(self):
        self.write('importer_state.json', json.dumps({'state': 'crashed', 'pid': self.dead_pid,
                                                      'error': 'KeyError: CH2(S)'}))
        response = self.get('?ended=1')
        self.assertContains(response, 'Identification stopped with an error')
        self.assertContains(response, reverse('importer_dashboard:job_error_log', args=[self.job.id]))

    def test_a_port_that_no_job_has_had(self):
        with patch('importer_dashboard.views.importer_listening', return_value=False):
            response = self.client.get(reverse('importer_dashboard:importer_page', args=[8999]) + '?ended=1')
        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, 'base.html')
        self.assertContains(response, 'No import job uses this port', status_code=404)
        self.assertContains(response, reverse('importer_dashboard:index'), status_code=404)


class OpenImporterTests(ImporterPageTestCase):
    def setUp(self):
        super().setUp()
        self.alive = subprocess.Popen(['sleep', '30'])
        self.addCleanup(self.alive.kill)
        self.write('importer_state.json', json.dumps({'state': 'awaiting_input', 'pid': self.alive.pid}))

    def test_a_running_importer_is_opened(self):
        response = self.get(listening=True)
        self.assertRedirects(response, f'/importer/{PORT}/', fetch_redirect_response=False)

    def test_another_page_of_the_importer_is_opened(self):
        response = self.get('?page=copied.html', listening=True)
        self.assertRedirects(response, f'/importer/{PORT}/copied.html', fetch_redirect_response=False)

    def test_a_page_that_is_not_an_importer_page_is_left_out(self):
        for page in ('//example.com/x.html', 'https://example.com', '../settings/', 'a b.html'):
            with self.subTest(page=page):
                response = self.get('?' + 'page=' + page, listening=True)
                self.assertRedirects(response, f'/importer/{PORT}/', fetch_redirect_response=False)

    @override_settings(IMPORTER_MODE='cluster')
    def test_an_importer_on_a_cluster_node_is_opened_without_a_check(self):
        with patch('importer_dashboard.views.importer_listening') as listening:
            response = self.client.get(self.url)
        listening.assert_not_called()
        self.assertRedirects(response, f'/importer/{PORT}/', fetch_redirect_response=False)

    def test_the_job_page_links_to_the_importer_through_this_page(self):
        with patch('importer_dashboard.views.get_job_manager'):
            response = self.client.get(reverse('importer_dashboard:job_detail', args=[self.job.id]))
        self.assertContains(response, f'href="{self.url}"')
        self.assertNotContains(response, f'href="/importer/{PORT}/"')

    def test_the_job_list_links_to_the_importer_through_this_page(self):
        ClusterJob.objects.filter(pk=self.job.pk).update(host='localhost')
        with patch('importer_dashboard.views.get_job_manager'):
            response = self.client.get(reverse('importer_dashboard:index'))
        self.assertContains(response, f'href="{self.url}"')


class ImporterListeningTests(TestCase):
    def test_a_port_with_a_listener(self):
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            server.listen()
            self.assertTrue(importer_listening(server.getsockname()[1]))

    def test_a_port_that_refuses_connections(self):
        # What nginx meets once the importer has exited: connect() fails with "Connection refused"
        with socket.socket() as server:
            server.bind(('127.0.0.1', 0))
            port = server.getsockname()[1]
        self.assertFalse(importer_listening(port))
