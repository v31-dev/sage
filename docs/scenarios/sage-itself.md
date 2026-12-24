# Sage itself

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- ⚡ ❌ 🔻 ⚠️0 Two Sages use the same domain. They share the platform's tunnel, and each deletes the other's Domain and internal discovery records at every DNS pass, as left over; nothing warns of it. You give each its own domain. `app/services/manager/domains.py:reconcile_dns`
