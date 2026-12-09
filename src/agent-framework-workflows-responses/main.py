# Copyright (c) Microsoft. All rights reserved.

from agent_framework_foundry_hosting import ResponsesHostServer
from dotenv import load_dotenv

from pipeline import build_pipeline_agent

# Load environment variables from .env file
load_dotenv()


def main():
    # The whole multi-agent pipeline is one workflow, exposed as a single agent and served
    # over the Responses protocol. See pipeline/workflow.py for the graph.
    # Pass the factory, not an instance: a WorkflowAgent holds run state in memory, so each request
    # gets its own, restored from that conversation's checkpoint. One shared instance could mix users.
    server = ResponsesHostServer(build_pipeline_agent)
    server.run()


if __name__ == "__main__":
    main()
