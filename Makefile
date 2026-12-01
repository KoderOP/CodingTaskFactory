# One-command entry points. Requires Docker running, git, and Python >= 3.12.
PY      ?= python3
VENV    ?= .venv
BIN     := $(VENV)/bin
COUNT   ?= 6

.PHONY: setup demo generate validate mutate test lint image docker-demo clean

setup:            ## create venv, install taskfactory + harbor 0.25.x, build base image
	$(PY) -m venv $(VENV)
	$(BIN)/pip install -q --upgrade pip
	$(BIN)/pip install -q -e ".[dev,harbor]"
	$(BIN)/harbor --version || true
	$(BIN)/tf prepare

demo:             ## reproduce the committed tasks end to end (replay LLM, no API key needed)
	TF_LLM_BACKEND=replay $(BIN)/tf run --count $(COUNT)

generate:         ## generate fresh tasks with the Anthropic API (needs ANTHROPIC_API_KEY, TF_MODEL)
	@test -n "$$ANTHROPIC_API_KEY" || (echo "ANTHROPIC_API_KEY is not set" && exit 1)
	@test -n "$$TF_MODEL" || (echo "TF_MODEL is not set, e.g. claude-opus-5-5" && exit 1)
	TF_LLM_BACKEND=anthropic $(BIN)/tf run --count $(COUNT) --candidates 10

validate:         ## harbor nop + oracle for every committed task
	$(BIN)/tf validate --all

mutate:           ## mutation testing for every committed task
	$(BIN)/tf mutate --all

test:             ## pipeline unit tests
	$(BIN)/pytest -q tests

lint:
	$(BIN)/ruff check src tools tests

image:            ## container image for the pipeline itself
	docker build -t tracii-task-factory .

docker-demo: image ## run `make demo` inside the pipeline container (Docker socket mounted)
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
	  -v "$(CURDIR)":"$(CURDIR)" -w "$(CURDIR)" tracii-task-factory \
	  sh -c "tf prepare && TF_LLM_BACKEND=replay tf run --count $(COUNT)"

clean:
	-git -C .cache/click worktree prune
	rm -rf .cache/work .cache/harbor-jobs
