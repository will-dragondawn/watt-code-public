"""The reading pipeline, moved from Watt v2 (reading-v2).

It reads local, already checked documents and calls an injected
``call_structured``; ``model`` and ``model_client`` build that callable on the
provider's OpenAI-compatible API.
"""
