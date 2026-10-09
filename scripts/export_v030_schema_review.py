"""Read-only, consistent live PostgreSQL schema export for candidate review."""
import hashlib
import json
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs/v0.30/schema'
APP = "n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%'"


def main():
    cfg = json.loads((ROOT / 'deployment/v030-runtime.json').read_bytes())
    engine = create_engine(cfg['database_url'])
    if engine.url.database != 'style_rotation_v030_candidate':
        raise ValueError('candidate_schema_export_only')
    OUT.mkdir(parents=True, exist_ok=True)
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as c:
        with c.begin():
            c.execute(text('SET TRANSACTION READ ONLY'))
            snapshot = c.scalar(text('SELECT pg_export_snapshot()'))
            meta = dict(exported_at=datetime.now(UTC).isoformat(),
                        database=c.scalar(text('SELECT current_database()')),
                        server_version=c.scalar(text('SHOW server_version')),
                        migration=list(c.execute(text('SELECT version_num FROM public.alembic_version')).scalars()),
                        scope='All non-system database schemas; no data; ownership omitted; cluster roles not exported')
            def query(sql):
                return [dict(r) for r in c.execute(text(sql)).mappings()]
            meta['schemas'] = query(f'SELECT n.nspname AS name FROM pg_namespace n WHERE {APP} ORDER BY 1')
            meta['relations'] = query(f"SELECT n.nspname AS schema,c.relname AS name,c.relkind AS kind,pg_get_partkeydef(c.oid) AS partition_key,obj_description(c.oid,'pg_class') AS comment FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE {APP} AND c.relkind IN ('r','p','v','m','f','S') ORDER BY 1,2")
            meta['columns'] = query(f"SELECT n.nspname AS schema,c.relname AS relation,a.attnum AS position,a.attname AS name,format_type(a.atttypid,a.atttypmod) AS type,a.attnotnull AS not_null,pg_get_expr(d.adbin,d.adrelid) AS default_expression,a.attidentity AS identity,a.attgenerated AS generated,col_description(c.oid,a.attnum) AS comment FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum WHERE {APP} AND c.relkind IN ('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped ORDER BY 1,2,3")
            meta['constraints'] = query(f"SELECT n.nspname AS schema,c.relname AS relation,k.conname AS name,k.contype AS type,pg_get_constraintdef(k.oid,true) AS definition,k.convalidated AS validated,rn.nspname AS referenced_schema,rc.relname AS referenced_relation FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace LEFT JOIN pg_class rc ON rc.oid=k.confrelid LEFT JOIN pg_namespace rn ON rn.oid=rc.relnamespace WHERE {APP} ORDER BY 1,2,3")
            meta['indexes'] = query(f"SELECT n.nspname AS schema,c.relname AS relation,ic.relname AS name,pg_get_indexdef(i.indexrelid) AS definition,i.indisvalid AS valid FROM pg_index i JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_class ic ON ic.oid=i.indexrelid WHERE {APP} ORDER BY 1,2,3")
            meta['triggers'] = query(f"SELECT n.nspname AS schema,c.relname AS relation,t.tgname AS name,pg_get_triggerdef(t.oid,true) AS definition FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE {APP} AND NOT t.tgisinternal ORDER BY 1,2,3")
            meta['routines'] = query(f"SELECT n.nspname AS schema,p.proname AS name,pg_get_function_identity_arguments(p.oid) AS arguments,pg_get_functiondef(p.oid) AS definition FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE {APP} AND p.prokind IN ('f','p') ORDER BY 1,2,3")
            meta['views'] = query(f"SELECT n.nspname AS schema,c.relname AS name,pg_get_viewdef(c.oid,true) AS definition FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE {APP} AND c.relkind IN ('v','m') ORDER BY 1,2")
            meta['extensions'] = query('SELECT extname AS name,extversion AS version FROM pg_extension ORDER BY 1')
            meta['runtime_boundary'] = dict(asset_dimension_heads=c.scalar(text('SELECT count(*) FROM data.asset_dimension_head')), membership_heads=c.scalar(text('SELECT count(*) FROM data.universe_membership_head')), consumers_fully_migrated=False)
            result = subprocess.run(['docker','exec','migratorybird-v025-p1-postgres','pg_dump','--schema-only','--no-owner','--snapshot='+snapshot,'--username='+engine.url.username,'--dbname='+engine.url.database],capture_output=True,check=True)
            sql = result.stdout
            if b'PostgreSQL database dump complete' not in sql:
                raise ValueError('incomplete_schema_dump')
    tables = [r for r in meta['relations'] if r['kind'] in ('r','p')]
    for table in tables:
        token = ('CREATE TABLE '+table['schema']+'.'+table['name']+' ').encode()
        if token not in sql:
            raise ValueError('table_missing_from_dump:'+table['name'])
    meta['summary'] = dict(table_count=len(tables), column_count=len(meta['columns']), foreign_keys=sum(r['type']=='f' for r in meta['constraints']), constraint_count=len(meta['constraints']), index_count=len(meta['indexes']), tables_by_schema=dict(Counter(r['schema'] for r in tables)))
    meta['ddl_sha256'] = hashlib.sha256(sql).hexdigest()
    (OUT/'candidate-schema-20260930.sql').write_bytes(sql)
    (OUT/'candidate-schema-20260930.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
    def cell(v):
        return str(v if v is not None else '—').replace('|','\\|').replace('\n','<br>')
    lines=['# 候鸟 v0.30 候选库完整关系结构', '',
           '这是从实际 PostgreSQL 实例读取的结构快照，不是规划图。SQL与字典使用同一个只读一致性快照。', '',
           f"- 数据库：`{meta['database']}`；PostgreSQL：{meta['server_version']}",
           f"- 导出时间：{meta['exported_at']}；迁移：`{meta['migration'][0]}`",
           f"- {len(tables)}张表、{len(meta['columns'])}列、{meta['summary']['foreign_keys']}条外键、{len(meta['indexes'])}个索引。",
           '- [完整可执行DDL](candidate-schema-20260930.sql)：包含表、类型、约束、索引、函数、触发器及数据库内权限等pg_dump支持的结构对象；不含业务数据，省略对象属主，不包含集群级角色定义。',
           '- [机器可读目录](candidate-schema-20260930.json)：字段、约束、索引、函数和快照摘要。',
           f"- 当前统一资产行情head为{meta['runtime_boundary']['asset_dimension_heads']}条，成员head为{meta['runtime_boundary']['membership_heads']}条；消费者尚未全部迁移。表存在不代表链路已接通或数据完整。", '',
           '## 分层与审查边界', '',
           '| Schema | 表数 | 职责 |', '|---|---:|---|']
    roles={'catalog':'证券、上市实例、代码区间、身份解析、生命周期、资产池定义', 'data':'来源与数据版本、质量、成员区间、因子版本、资产池兼容发布及统一入口', 'lineage':'产物及依赖血缘', 'ops':'采集来源、任务、覆盖、缺口、刷新和运行状态', 'product':'产品版本、模型状态、研究证据、回测与推荐', 'public':'Alembic迁移版本'}
    for schema,count in meta['summary']['tables_by_schema'].items():lines.append(f'| {schema} | {count} | {roles.get(schema, "")} |')
    lines += ['', '关系库并非储存全部行情逐行明细的唯一介质。当前DatasetRevisionReader使用PostgreSQL裁剪版本/分区元数据，再读取Parquet事实文件；原始响应另入数据湖。原始湖对象内容、Parquet列结构、JSONB内部业务协议不等于PostgreSQL列定义，本文件不冒称覆盖这些独立契约。', '',
              '`data.asset_pool_*`、`data.research_asset_state_interval`、`data.production_eligibility_snapshot`等仍属于当前实际结构。它们包含旧运行路径的发布或派生信息，不能因为目标架构已确定就从本次完整schema中省略。统一行情和成员入口分别为`data.asset_dimension_head`和`data.universe_membership_head`。', '',
              '目前没有独立命名为基本面、宏观、新闻事件的业务事实表；通用数据版本/JSONB支持不等于这些维度已有完整字段契约。多维分析仍属于后续建设。', '', '## 全部表与字段', '']
    for r in tables:
        name=r['schema']+'.'+r['name']
        lines += [f'### {name}', '', '| 字段 | PostgreSQL类型 | 允许NULL | 默认值/生成表达式 |', '|---|---|---|---|']
        for col in meta['columns']:
            if (col['schema'],col['relation'])==(r['schema'],r['name']):
                lines.append(f"| `{col['name']}` | {cell(col['type'])} | {'否' if col['not_null'] else '是'} | {cell(col['default_expression'])} |")
        for label,key in [('约束','constraints'),('索引','indexes'),('触发器','triggers')]:
            subset=[x for x in meta[key] if (x['schema'],x['relation'])==(r['schema'],r['name'])]
            if subset:
                lines += ['', label+'：', '']
                for item in subset: lines += ['```sql',item['definition']+';', '```']
        lines.append('')
    lines += ['## 数据库函数、视图与扩展', '']
    for key in ['routines','views']:
        lines.append(f"{key}：{len(meta[key])}个。")
        for item in meta[key]: lines += ['', f"### {item['schema']}.{item['name']}", '', '```sql',item['definition'],'```']
    lines += ['', '扩展：'+', '.join(x['name']+' '+x['version'] for x in meta['extensions']), '', 'DDL SHA-256：`'+meta['ddl_sha256']+'`', '']
    (OUT/'SCHEMA_REVIEW_20260930.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps(meta['summary'],ensure_ascii=False));print('DDL bytes',len(sql));print('output',OUT)


if __name__ == '__main__':
    main()
