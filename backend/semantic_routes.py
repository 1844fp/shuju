"""Tenant scope is exclusively the current_db context."""
import json
import knowledge_governance as governance
from datetime import date
from fastapi import HTTPException
from sqlalchemy import select
from agents.semantic import Semantic
engine=Semantic()
def install(app):
 @app.get('/api/v1/knowledge/semantic-status')
 def status(): return engine.info()
 @app.post('/api/v1/knowledge/semantic-initialize')
 def initialize(): return engine.initialize()
 @app.get('/api/v1/knowledge/semantic-search')
 def search(q:str,as_of:date|None=None,version:str|None=None,limit:int=5,project_id:governance.Id|None=None):
  if engine.status!='ready':raise HTTPException(503,engine.info())
  if project_id is not None:items=governance.search_docs(project_id)
  else:
   db=core.current_db();meta.create_all(db)
   with db.connect() as c: items=[json.loads(x) for x in c.execute(select(docs.c.payload)).scalars()]
  items=effective_documents(items,as_of,version)
  try:
   matches=engine.search(q,items,as_of.isoformat() if as_of else None,version,limit)
   matches=governance.recheck(project_id,items,matches)
   return {**engine.info(),'matches':matches,'evidence_status':'matches_found' if matches else 'no_matching_evidence'}
  except ValueError as exc:raise HTTPException(422,str(exc))

 @app.get('/api/v1/knowledge/hybrid-search')
 def hybrid(q:str,as_of:date|None=None,version:str|None=None,limit:int=5,project_id:governance.Id|None=None):
  if engine.status!='ready':raise HTTPException(503,engine.info())
  from agents.hybrid import hybrid_search,verify_citations
  if project_id is not None:items=governance.search_docs(project_id)
  else:
   db=core.current_db();meta.create_all(db)
   with db.connect() as c:items=[json.loads(x) for x in c.execute(select(docs.c.payload)).scalars()]
  items=effective_documents(items,as_of,version)
  try:matches=hybrid_search(q,items,engine,as_of=as_of.isoformat() if as_of else None,version=version,limit=limit)
  except ValueError as ex:raise HTTPException(422,str(ex)) from None
  matches=governance.recheck(project_id,items,matches)
  return {'matches':matches,'method':'bm25_semantic_rrf','citation_validation':verify_citations(matches,items),'evidence_status':'matches_found' if matches else 'no_matching_evidence'}

# Resolve the host after install() is defined so direct module tests cannot cycle.
import app as core
from knowledge_vectors import docs,meta,effective_documents
