# Shortcuts for the common jobs. Needs Docker running, git and Python 3.12+.
PY      ?= python3
VENV    ?= .venv
BIN     := $(VENV)/bin
COUNT   ?= 6

.PHONY: setup demo generate validate mutate test lint image docker-demo clean

setup:            ## install everything and prepare click (first time only)
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev,harbor]"
	$(BIN)/harbor --version || true
	$(BIN)/tf prepare

demo:             ## rebuild the six showcase tasks end to end (no API key needed)
	TF_LLM_BACKEND=replay $(BIN)/tf run --count $(COUNT)

generate:         ## make new tasks with a live AI (Groq or Gemini, keys in .env)
	@test -f .env || (echo "No .env: run 'cp .env.example .env' and put your API key in it" && exit 1)
	$(BIN)/tf run --count $(COUNT) --candidates 10

validate:         ## check every task grades correctly with Harbor
	$(BIN)/tf validate --all

mutate:           ## check every task's tests catch deliberate bugs
	$(BIN)/tf mutate --all

test:             ## run the pipeline's own unit tests
	$(BIN)/pytest -q tests

lint:
	$(BIN)/ruff check src tools tests

image:            ## build a Docker image of the pipeline itself
	docker build -t tracii-task-factory .

docker-demo: image ## run the demo inside that Docker image
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
	  -v "$(CURDIR)":"$(CURDIR)" -w "$(CURDIR)" tracii-task-factory \
	  sh -c "tf prepare && TF_LLM_BACKEND=replay tf run --count $(COUNT)"

clean:
	-git -C .cache/click worktree prune
	rm -rf .cache/work .cache/harbor-jobs
