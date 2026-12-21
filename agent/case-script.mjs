import {readdir,readFile} from 'node:fs/promises';
import {join} from 'node:path';
import {clean} from '../analysis/readers.mjs';

// Send the declared case implementation, never the prepared fixture or account.
// A generated case may share a run() closure with other cases, so also include
// the source module that declares its ID.
export async function caseScript(testCase,repo){
  const source=testCase.source??testCase;
  const methods={};
  for(const key of ['run','plan','agentTools','continuation','resumeWhen']){
    if(typeof source[key]==='function')methods[key]=source[key].toString().split('\n').map(clean).join('\n');
  }
  const files=[];
  const id=source.id;
  if(typeof id==='string' && /^[a-zA-Z0-9_-]+$/.test(id)){
    for(const name of await readdir(join(repo,'cases')).catch(()=>[])){
      if(!name.endsWith('.mjs') || /account|credential|secret|fixture/i.test(name))continue;
      const body=await readFile(join(repo,'cases',name),'utf8').catch(()=>undefined);
      if(body && body.includes(`'${id}'`) || body && body.includes(`"${id}"`)){
        files.push({name,source:body.split('\n').map(clean).join('\n')});
      }
    }
  }
  return {id,title:clean(source.title),methods,files};
}
