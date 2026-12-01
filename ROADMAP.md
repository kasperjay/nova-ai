# Nova roadmap

## Implemented and verified locally

- Desktop and phone messages wake Nova and queue through cloud reconnects; six automated regression checks cover readiness, ordering, and delivery errors.

- Nova branding in desktop panels, notifications, and the phone dashboard.
- Offline Nova / Hey Nova wake detection, with local capture independent of cloud-session reconnects and recovery after device/capture interruptions.
- All 30 documented Gemini voice choices, descriptions, and a browser audition link.
- Structured homelab Docker/Compose controls with an on-screen confirmation gate for changes.
- Magic Hour Cortana audition plugin with masked local credentials, voice-catalog checks, resumable job polling, cached replay, and generation timing.

## Pending live verification or access

- Enter a Magic Hour API key locally, generate/listen to Cortana, and measure actual latency and charged credits. No authenticated audition has been confirmed yet.
- Complete Proxmox authentication. VM command planning is implemented; actual Proxmox control is not verified.
- Consider a full Magic Hour speech provider only after the audition meets conversational latency expectations.
- Consider optional RVC output conversion after a model and practical inference host are selected.

## Maintenance

- Preserve the microphone/wake and confirmation-gate regression checks.
- Update docs and commit/push verified changes to kasperjay/nova-ai.
- Keep runtime/private data and downloaded models outside version control.
