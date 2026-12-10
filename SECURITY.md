# Security and private data

Run the dashboard on loopback for a single trusted operator. Access to the dashboard can expose run records, settings and hardware controls. The optional researcher's full-container mode allows shell commands within its configured mounts. Grant access only to the specific output directories required for analysis.

Keep API keys, model credentials, webhook secrets, authorization headers, private endpoints and hardware configuration in a local configuration or environment variables. A masked value in the interface may still be present on disk. Run directories can hold complete provider payloads, prompt history, user notes, camera images, audio, device state and reports. Researcher configuration and databases can also contain credentials and conversations.

If you discover an exposed key, revoke or rotate it at the provider. Remove the value from the candidate tree and review repository history, tags and published artifacts for earlier copies. An ignore rule applies only to untracked files. Earlier commits and downloaded clones retain their contents.

For a security report, use GitHub's **Report a vulnerability** option if the repository has private vulnerability reporting enabled, or contact a maintainer through a verified private channel. Include the affected revision and a synthetic reproducer. Keep credentials, private endpoints, full traces and hardware images out of public issues and pull requests.
