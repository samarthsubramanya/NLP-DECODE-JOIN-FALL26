import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
from run_sparse_pipeline import combine_graphs, default_work_directory, reuse_sparse_inputs, reusable_profiles


def graph(db):
    node = f'{db}-node'
    table = f'{db}.table'
    return {'nodes': {node: {'db_id': db}}, 'edges': {}, 'edge_to_nodes': {}, 'node_to_edges': {},
            'table_node_map': {'by_table': {table: {'all_nodes': [node]}},
                               'by_node': {node: {'table_name': table}}}}


def test_combine_preserves_every_database_and_actual_sparse_condition(tmp_path):
    for db in ('dw', 'nova'):
        (tmp_path / f'{db}.json').write_text(json.dumps(graph(db)))
    # Export metadata is not a database graph and must not be loaded.
    (tmp_path / 'refined.json').write_text('{}')
    condition = {'dataset': 'beaver_obfuscated', 'mode': 'fk_null', 'rate': 0.9, 'seed': 0}
    combined = combine_graphs(tmp_path, ['dw', 'nova'], condition)
    assert set(combined['nodes']) == {'dw-node', 'nova-node'}
    assert set(combined['table_node_map']['by_table']) == {'dw.table', 'nova.table'}
    assert combined['sparse_condition'] == condition


def test_combine_rejects_colliding_identifiers(tmp_path):
    for db in ('dw', 'nova'):
        (tmp_path / f'{db}.json').write_text(json.dumps(graph('same')))
    with pytest.raises(ValueError, match='Duplicate nodes'):
        combine_graphs(tmp_path, ['dw', 'nova'], {})


def test_combine_requires_every_expected_database(tmp_path):
    (tmp_path / 'dw.json').write_text(json.dumps(graph('dw')))
    with pytest.raises(FileNotFoundError):
        combine_graphs(tmp_path, ['dw', 'nova'], {})


def test_portable_default_workspaces_do_not_resume_template_runs():
    portable = default_work_directory('beaver_obfuscated', 'fk_null_0.9_s0', True)
    template = default_work_directory('beaver_obfuscated', 'fk_null_0.9_s0', False)
    assert portable != template
    assert portable.parts[-3:] == ('nl', 'beaver_obfuscated', 'fk_null_0.9_s0')
    assert template.parts[-3:] == ('sparse_runs', 'beaver_obfuscated', 'fk_null_0.9_s0')


@pytest.mark.parametrize('provenance_key', ['provenance_manifest', 'gold_manifest'])
def test_reused_sparse_inputs_require_matching_condition_and_mask(tmp_path, provenance_key):
    import duckdb
    inputs = tmp_path/'inputs'
    inputs.mkdir()
    database = inputs/'benchmark.duckdb'
    with duckdb.connect(str(database)) as con:
        con.execute('CREATE TABLE example AS SELECT 1 AS id')
    condition = {'dataset':'example_stripped','mode':'fk_null','rate':.9,'seed':0}
    manifest = {'databases':[{'db_id':'example','schema':'example','source':'documented.duckdb',
                             'source_bytes':123,'source_columns':[['child','parent_id']],
                             'target_columns':[['parent','id']]}]}
    provenance = tmp_path/'manifest.json'
    provenance.write_text(json.dumps(manifest))
    (inputs/'condition.json').write_text(json.dumps({'sparse_condition':condition,
        provenance_key:str(provenance),'files':['benchmark.duckdb']}))
    destination = tmp_path/'reused'
    reuse_sparse_inputs(inputs,destination,manifest,condition)
    assert destination.is_symlink() and (destination/'benchmark.duckdb').resolve()==database.resolve()
    with pytest.raises(ValueError,match='different condition'):
        reuse_sparse_inputs(inputs,tmp_path/'wrong_condition',manifest,{**condition,'rate':.5})
    changed = json.loads(json.dumps(manifest))
    changed['databases'][0]['source_columns']=[['child','different_column']]
    with pytest.raises(ValueError,match='different source data or perturbation columns'):
        reuse_sparse_inputs(inputs,tmp_path/'wrong_mask',changed,condition)
    assert not (tmp_path/'wrong_mask').exists()


def test_profile_cache_rejects_changed_code_options_and_input(tmp_path):
    import importlib.metadata
    import os
    previous=tmp_path/'previous'
    inputs=previous/'databases'
    inputs.mkdir(parents=True)
    data=inputs/'benchmark.duckdb'
    data.write_bytes(b'unchanged input')
    workspace=tmp_path/'current'
    for root in [workspace,previous/'workspace']:
        (root/'src').mkdir(parents=True)
        for name in ['profile_columns.py','duckdb_driver.py']:(root/'src'/name).write_text(name)
    directory=previous/'workspace/out/profiles/example_stripped'
    directory.mkdir(parents=True)
    profile=directory/'example.json'
    profile.write_text(json.dumps({'dataset':'example_stripped','db_id':'example','seed':0,
        'duckdb_schema':'example','tables':{'child':{},'parent':{}}}))
    command=['python','src/profile_columns.py','--dataset','example_stripped','--force','--seed','0']
    state={'stages':{'02_profile':{'status':'complete','command':command}}}
    state_path=previous/'run.json'
    state_path.write_text(json.dumps(state))
    (previous/'environment.json').write_text(json.dumps({'duckdb':importlib.metadata.version('duckdb')}))
    dbs=[{'db_id':'example','duckdb_schema':'example','duckdb_file':'benchmark.duckdb','tables':['child','parent']}]
    assert reusable_profiles(inputs,workspace,'example_stripped',0,dbs)==[profile]
    (workspace/'src/profile_columns.py').write_text('changed implementation')
    assert reusable_profiles(inputs,workspace,'example_stripped',0,dbs) is None
    (workspace/'src/profile_columns.py').write_text('profile_columns.py')
    state['stages']['02_profile']['command']=command+['--dense-pick','0']
    state_path.write_text(json.dumps(state))
    assert reusable_profiles(inputs,workspace,'example_stripped',0,dbs) is None
    state['stages']['02_profile']['command']=command
    state_path.write_text(json.dumps(state))
    later=profile.stat().st_mtime_ns+1000000
    os.utime(data,ns=(later,later))
    assert reusable_profiles(inputs,workspace,'example_stripped',0,dbs) is None
