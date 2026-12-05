"""Offline defaults applied before the provider/SDK test modules are imported."""

import os

# Loading the provider library must not fetch a remote price map or start tracing.
# Tests replace the completion boundary; these are not real provider smoke tests.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"
