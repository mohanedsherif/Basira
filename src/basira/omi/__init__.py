"""
Omi platform integration for Basira.

  protocol  Omi BLE UUIDs + audio / photo / button packet parsing
  device    one shared BLE connection (bleak) with auto-reconnect
  audio     Omi mic as a voice-command audio source ("omi_ble")
  photo     on-demand Omi Glass photos for describe / read
  controls  Omi button → Basira actions, battery warnings
  sync      optional push of the local memory log to the wearer's Omi account
  app_server  optional Omi chat tools: Omi app chat can query Basira memory or speak through it
  scan      python -m basira.omi.scan — find a device, test photo and mic

Protocol details are adapted from Omi by Based Hardware (MIT), see
THIRD_PARTY_NOTICES.md and licenses/OMI-MIT.txt.
"""
