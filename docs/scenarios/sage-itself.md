# Sage itself

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- 🔧 ❌ ⚠️7 Sage starts but can't set up its domain, because Cloudflare refuses or can't be reached and Sage has no valid certificate yet: after its tries it exits, and its page never opens. Discord got "Manager started." before that, and gets it again at each further start, but no notice of the failure: only the container's output says why. `app/main.py:main`
- ⚡ ❌ 🔻 ⚠️0 Two Sages use the same domain. They share the platform's tunnel, and each deletes the other's Domain and internal discovery records at every DNS pass, as left over; nothing warns of it. You give each its own domain. `app/services/manager/domains.py:reconcile_dns`
