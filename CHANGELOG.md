# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Plugin package that loads in NetBox 4.7.
- Plan of the PTP and SyncE timing of a network: timing domains, clocks, ports and sources for ten PTP profiles, with rules that differ by profile (the three ITU-T telecom profiles are checked in most detail). It comes with a source tree, activation of planned clocks, change of the primary source, time-error budget, warnings, a view of what happens when a clock fails, drift check, CSV import and export, REST and GraphQL API, a config template for ptp4l and documentation.
- Product page and tutorial with pictures.
- Clone and Create & Add Another that carry over the `master_only` value of a port and the empty limits of a domain, until another clock or profile is chosen.
- Edit forms of a source and a port that take back a newly chosen port, interface or IP address when it does not fit the chosen clock, and show the stored one again. An IP address of the stored interface stays while the form shows that interface.
- Help button of the add and edit forms that opens the description of the model in the documentation.
