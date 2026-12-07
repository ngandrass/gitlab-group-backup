#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# MIT License
#
# Copyright (c) 2022 Niels Gandraß <niels@gandrass.de>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import logging
import os
import threading
import time

import gitlab
import requests.exceptions

from cli import CLI
from config import Config

CLI = CLI()
CFG = Config()
LOG = logging.getLogger(__name__)


class GitLabGroupBackup:
    """
    Creates full backups of a GitLab group including its subgroups and all projects via the GitLab API.
    """

    def __init__(self):
        self.VERSION = (1, 5, 0)
        """ Current semantic version number """

        self.GitLab = None
        """ GitLab API library object """

        self.output_path = None
        """ Root output path all backup files are written to """

        self.backup_date_str = datetime.today().strftime('%Y-%m-%d_%H%M%S')
        """ Fixed date string for this backup """

        self.pool = None
        """ Thread pool executing all export jobs """

        self.jobs = []
        """ Futures of all submitted export jobs """

    def main(self) -> None:
        """
        Main program routine
        """
        # Parse config and setup logging
        CFG.add_config_values(CLI.parse_args())
        CFG.parse_config_file()

        threading.current_thread().name = 'main'
        logging.basicConfig(
            encoding="utf-8",
            level=CFG.get("loglevel"),
            format='%(asctime)s %(levelname)-7s [%(threadName)-5s] %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        LOG.debug(f"Config: {CFG.CONFIG}")
        LOG.debug(f"GitLab Group Backup version: {self.VERSION}")

        # Bootstrap
        self.output_path = self._get_output_path()
        LOG.info(f"Writing all backups to: {os.path.abspath(self._get_output_path())}")
        if not self._perform_gitlab_auth():
            exit(1)

        # Create backups
        group_ids = CFG.get('group_id')
        LOG.info(f"Backing up the following group(s): {group_ids}")
        self.pool = ThreadPoolExecutor(max_workers=CFG.get('parallel_jobs'), thread_name_prefix='job')
        try:
            if type(group_ids) == list:
                for group_id in group_ids:
                    self._do_full_backup(group_id)
            else:
                self._do_full_backup(group_ids)

            for done, job in enumerate(as_completed(self.jobs), start=1):
                job.result()  # Re-raises errors of failed jobs
                LOG.info(f"Progress: {done}/{len(self.jobs)} ({done / len(self.jobs):.0%}) exports finished")
        finally:
            self.pool.shutdown(cancel_futures=True)  # Drops queued jobs on failure

        LOG.info(f"Finished backup of all groups")

    def _perform_gitlab_auth(self) -> bool:
        """
        Authenticates at the GitLab API

        :returns True, if auth was successful
        """
        try:
            self.GitLab = gitlab.Gitlab(url=CFG.get("gitlab_url"), private_token=CFG.get('access_token'))
            self.GitLab.auth()
            LOG.info(f"Authentication at {CFG.get('gitlab_url')} successful.")
            return True
        except requests.exceptions.ConnectionError as e:
            LOG.error(f"Connection to GitLab API at {CFG.get('gitlab_url')} could not be established: {e}")
        except gitlab.exceptions.GitlabAuthenticationError as e:
            LOG.error(f"Authentication at {CFG.get('gitlab_url')} failed: {e.error_message}")

        return False

    def _get_output_path(self) -> os.path:
        """
        :return: Root output path for this backup, based on CFG values
        """
        if self.output_path:
            return self.output_path

        if CFG.get('create_subdir'):
            return os.path.join(CFG.get('output_dir'), self.backup_date_str)
        else:
            return os.path.normpath(CFG.get('output_dir'))

    def _do_full_backup(self, root_group_id) -> None:
        """
        Performes a full backup of the GitLab group with ID root_group_id.
        Includes all repositories and subgroups.

        :param root_group_id: ID of the group to start the backup at
        """
        # Get root group and all subgroups from API
        root_group = self.GitLab.groups.get(root_group_id)
        LOG.debug(f"Root group: {root_group}")
        LOG.info(f"Found root group: {root_group.full_name} (ID: {root_group.id}) - {root_group.web_url}")

        LOG.info(f"Querying all subgroups recursively ...")
        subgroups = []
        for subgroup in root_group.descendant_groups.list(get_all=True):
            subgroups.append(self.GitLab.groups.get(subgroup.id))

        # Queue backups of all groups and their projects
        for group in [root_group] + subgroups:
            LOG.info(f"Group {group.full_path} (ID {group.id}): queuing backup - {group.web_url}")
            filestore_path = os.path.join(self._get_output_path(), group.full_path)
            os.makedirs(filestore_path, exist_ok=True)

            self.jobs.append(self.pool.submit(self._backup_group, group, filestore_path))
            for project in group.projects.list(get_all=True):
                self.jobs.append(self.pool.submit(self._backup_project, self.GitLab.projects.get(project.id), filestore_path))

    def _backup_group(self, group, filestore_path) -> None:
        """
        Creates a backup of the metadata of the given group
        """
        name = f"Group {group.full_path} (ID {group.id})"
        export_try = 0
        while export_try < CFG.get('export_retry_count'):
            export_try += 1
            try:
                export = group.exports.create()
                time.sleep(CFG.get('group_backup_backoff_sec'))
                backup_file = os.path.join(filestore_path, f"group_{group.path}_{group.id}_{self.backup_date_str}.tar.gz")
                with open(backup_file, 'wb') as f:
                    LOG.info(f"{name}: writing {backup_file}")
                    export.download(streamed=True, action=f.write)
                    break
            except Exception as e:
                if export_try == CFG.get('export_retry_count'):
                    LOG.error(f"{name}: export failed (try {export_try}/{CFG.get('export_retry_count')}): {e}, exiting")
                    raise SystemExit(f"Exited with error: {e}")
                else:
                    LOG.warning(f"{name}: export failed (try {export_try}/{CFG.get('export_retry_count')}): {e}, retrying ...")

    def _backup_project(self, project, target_dir) -> None:
        """
        Creates a backup of the given project
        """
        name = f"Project {project.path_with_namespace} (ID {project.id})"
        export_try = 0
        while export_try < CFG.get('export_retry_count'):
            export_try += 1
            try:
                # Trigger export routine
                export = project.exports.create()

                # Wait for export to finish
                export.refresh()
                LOG.info(f"{name}: export started - {project.web_url}")
                while export.export_status != 'finished':
                    time.sleep(1)
                    export.refresh()

                # Download the exported archive
                backup_file = os.path.join(target_dir, f"{project.path}_{project.id}_{self.backup_date_str}.tar.gz")
                with open(backup_file, 'wb') as f:
                    LOG.info(f"{name}: writing {backup_file}")
                    export.download(streamed=True, action=f.write)
                    break
            except Exception as e:
                if export_try == CFG.get('export_retry_count'):
                    LOG.error(f"{name}: export failed (try {export_try}/{CFG.get('export_retry_count')}): {e}, exiting")
                    raise SystemExit(f"Exited with error: {e}")
                else:
                    LOG.warning(f"{name}: export failed (try {export_try}/{CFG.get('export_retry_count')}): {e}, retrying ...")


if __name__ == "__main__":
    GLGB = GitLabGroupBackup()
    GLGB.main()
