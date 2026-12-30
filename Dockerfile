FROM python:3.14-slim-trixie

ENV PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --user-group --create-home robopilot \
    && install -d -m 0700 -o robopilot -g robopilot /app/.robopilot

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt \
    && python -m pip check

COPY robopilot/__init__.py robopilot/__main__.py robopilot/chooser.py \
     robopilot/adapters.py robopilot/agent_runtime.py robopilot/autonomy.py robopilot/commands.py robopilot/credentials.py \
     robopilot/integrations.py robopilot/project_flow.py robopilot/project_review.py robopilot/request_policy.py \
     robopilot/planning.py robopilot/metrics.py robopilot/sim2real.py robopilot/mcp_bridge.py \
     robopilot/h10.py robopilot/experiment_layout.toml robopilot/h10_evaluation.py robopilot/h10_search.py robopilot/rl_environment.py \
     robopilot/rl_signals.py robopilot/project_commands.py robopilot/project_files.py \
     robopilot/project_scan.py robopilot/project_report.py \
     robopilot/transport.py robopilot/pc_tools.py \
     robopilot/linux_resources.py robopilot/linux_gpu.py robopilot/linux_journal.py robopilot/linux_keyring.py \
     robopilot/catalog.py robopilot/graph.py robopilot/knowledge.py robopilot/memory.py robopilot/model_picker.py \
     robopilot/offline.py robopilot/privacy.py robopilot/profiles.py robopilot/providers.py \
     robopilot/meter.py robopilot/pricing.py robopilot/openai_responses.py robopilot/settings_panel.py \
     robopilot/robot.py robopilot/session.py robopilot/tools.py \
     robopilot/operations.py robopilot/system_tools.py robopilot/telemetry.py \
     robopilot/ros_read.py robopilot/serial_capture.py \
     robopilot/training.py robopilot/ui.py robopilot/ui.tcss ./robopilot/
COPY skills/robot.md skills/yolo.md skills/locomotion.md skills/operations.md ./skills/
COPY knowledge/robot.md knowledge/yolo.md knowledge/locomotion.md knowledge/operations.md ./knowledge/

USER robopilot
ENV HOME=/home/robopilot
RUN python -c "import faiss, langgraph.graph, textual" \
    && python -m robopilot --stateless --ask "/sources" \
    && python -m robopilot --stateless --ask "/help" > /dev/null
ENTRYPOINT ["python", "-m", "robopilot"]
