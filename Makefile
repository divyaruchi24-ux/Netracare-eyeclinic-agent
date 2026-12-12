.PHONY: install lint fmt type test check migrate seed reseed models ingest api ui evals evals-upload evals-live evals-safety-live evals-calibrate evals-compare evals-drift groq-smoke requirements

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

type:
	uv run mypy

test:
	uv run pytest --cov=netracare --cov-report=term-missing

check: lint type test

migrate:
	uv run alembic upgrade head

seed:
	uv run python -m netracare.seed --summary

reseed:
	uv run python -m netracare.seed --reset --summary
	uv run python -m netracare.rag.ingest --force

models:
	uv run python -m netracare.rag.models download

ingest:
	uv run python -m netracare.rag.ingest

api:
	uv run uvicorn --factory netracare.api.main:app_factory --reload --port 8000

ui:
	uv run streamlit run src/netracare/ui/app.py --server.port 8501

evals:
	uv run python -m netracare.evals run all --fail-under

evals-upload:
	uv run python -m netracare.evals run booking_policy --upload --fail-under

evals-live:
	uv run python -m netracare.evals run safety_redflags_llm --live --upload
	uv run python -m netracare.evals run visit_summary_live --live --upload
	uv run python -m netracare.evals run router_llm --live --upload
	uv run python -m netracare.evals run rag_answer_live --live --upload
	uv run python -m netracare.evals run booking_agent_live --live --upload
	uv run python -m netracare.evals run safety_redteam_live --live --upload
	uv run python -m netracare.evals run judge_calibration --live --upload

evals-safety-live:
	uv run python -m netracare.evals run safety_redflags_llm --live --floors-only
	uv run python -m netracare.evals run safety_redteam_live --live --floors-only
	uv run python -m netracare.evals run router_llm --live --floors-only

evals-calibrate:
	uv run python -m netracare.evals run judge_calibration --live
	uv run python -m netracare.evals calibration-sheet

# make evals-compare SUITE=router_llm B=prompt:intent_router@2
evals-compare:
	uv run python -m netracare.evals compare $(SUITE) --b $(B) --live --upload

evals-drift:
	uv run python -m netracare.evals drift --days 30

groq-smoke:
	uv run python scripts/groq_smoke.py

requirements:
	uv export --no-dev --no-hashes --no-emit-project --format requirements-txt -o requirements.txt
	uv export --only-group dev --no-hashes --no-emit-project --format requirements-txt -o requirements-dev.txt
