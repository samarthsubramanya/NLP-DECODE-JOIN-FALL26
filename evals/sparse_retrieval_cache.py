"""Exact memoization around the unchanged JoinGR search functions."""
import hashlib
import importlib
import json
import os
from pathlib import Path

import numpy as np


class QueryEncoder:
    """Cache raw single-text encodings; JoinGR still performs its own normalization."""

    def __init__(self, model, directory, identity):
        self.model = model
        digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        self.directory = Path(directory) / digest
        self.directory.mkdir(parents=True, exist_ok=True)
        self.memory = {}

    def encode(self, texts):
        if len(texts) != 1:
            return self.model.encode(texts)
        text = texts[0]
        if text not in self.memory:
            path = self.directory / (hashlib.sha256(text.encode()).hexdigest() + '.npy')
            if path.exists():
                vector = np.load(path, allow_pickle=False)
            else:
                vector = self.model.encode(texts)
                temporary = path.with_suffix(f'.{os.getpid()}.tmp')
                with temporary.open('wb') as stream:
                    np.save(stream, vector, allow_pickle=False)
                temporary.replace(path)
            self.memory[text] = vector
        return self.memory[text]


class GraphScores:
    """Memoize table scores per query and outgoing edges per immutable graph."""

    def __init__(self, search_function):
        self.module = importlib.import_module(search_function.__module__)
        self.tables = {}
        self.outgoing = {}

    def begin_query(self):
        self.tables.clear()

    def __enter__(self):
        self.original_score = self.module.table_score
        self.original_outgoing = self.module._outgoing_join_edges

        def score(table, *args):
            if table not in self.tables:
                self.tables[table] = self.original_score(table, *args)
            return self.tables[table]

        def outgoing(table, *args):
            if table not in self.outgoing:
                self.outgoing[table] = self.original_outgoing(table, *args)
            return self.outgoing[table]

        self.module.table_score = score
        self.module._outgoing_join_edges = outgoing
        return self

    def __exit__(self, *args):
        self.module.table_score = self.original_score
        self.module._outgoing_join_edges = self.original_outgoing
