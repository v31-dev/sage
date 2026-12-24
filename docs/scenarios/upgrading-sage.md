# Upgrading Sage

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- 🔧 ✅ 🗑️ A new version of Sage no longer has a section or a field of the settings: its saved value is deleted at the start. Only Sage's own output says so for a section, and nothing for a field. `app/services/settings.py:load_all`
