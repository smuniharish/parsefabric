"""Adapters between ParseFabric and agent frameworks or provenance systems.

Each integration is an optional module with its own extra; the core package
never imports a framework. `parsefabric.integrations.langchain` requires
``parsefabric[langchain]`` and `parsefabric.integrations.agxai` requires
``parsefabric[agxai]``.
"""
