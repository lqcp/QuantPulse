CXX ?= g++
OPT ?= -O2
FLAGS = -DQP_PG -std=c++17 -pthread -g0 -fno-fast-math -ffp-contract=off $(OPT) -Iexecution -Istorage -Imarket -Imonitor -Irisk
SQL = $(shell python3 -c "import ctypes.util as c;print(' '.join('-l:'+c.find_library(n) for n in ('pq','json-c')))")
LIBS = $(SQL) -lssl -lcrypto -lcurl -pthread
LIVE = -DHH_CONTROL -DHH_LIVE
CORE = execution/main.cpp $(wildcard execution/*.hpp risk/*.hpp market/*.hpp monitor/*.hpp storage/*.hpp) storage/sql.h risk/parameters.hpp
API = strategy/worker.cpp storage/pg.hpp storage/market_pg.hpp storage/market_reader.hpp execution/common.hpp risk/permissions.hpp risk/parameters.hpp storage/sql.h
.PHONY: all workers host test clean
all: workers host
workers: strategy/rotation/worker-demo strategy/rotation/worker-live strategy/zhipu/worker-live
host: bin/pulse bin/pulse-demo6 bin/pulse-live bin/pulse-rotation
bin:
	mkdir -p $@
bin/pulse: $(CORE) | bin
	$(CXX) $(FLAGS) $< -o $@ $(LIBS)
bin/pulse-demo6: $(CORE) | bin
	$(CXX) $(FLAGS) -DHH_CONTROL $< -o $@ $(LIBS)
bin/pulse-rotation: $(CORE) | bin
	$(CXX) $(FLAGS) $(LIVE) $< -o $@ $(LIBS)
bin/pulse-live: $(CORE) | bin
	$(CXX) $(FLAGS) $(LIVE) -DQP_SINGLE $< -o $@ $(LIBS)
strategy/rotation/worker-demo: $(API) strategy/rotation/rank.hpp
	$(CXX) $(FLAGS) -Istrategy/rotation $< -o $@ $(SQL)
strategy/rotation/worker-live: $(API) strategy/rotation/rank.hpp
	$(CXX) $(FLAGS) $(LIVE) -Istrategy/rotation $< -o $@ $(SQL)
strategy/zhipu/worker-live: $(API) strategy/zhipu/rank.hpp
	$(CXX) $(FLAGS) $(LIVE) -DQP_SINGLE -Istrategy/zhipu $< -o $@ $(SQL)
test: all
	python3 -B tests/regress.py
	python3 -B tests/contract.py
	python3 -B tests/core.py
	python3 -B tests/port_v2.py
	python3 -B tests/observer.py
	python3 -B tests/market_snapshot.py
	python3 -B tests/pg_offline.py
clean:
	rm -f bin/pulse bin/pulse-demo6 bin/pulse-live bin/pulse-rotation strategy/rotation/worker-demo strategy/rotation/worker-live strategy/zhipu/worker-live
