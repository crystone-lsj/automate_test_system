// An observation with value []/false/0 is still conclusive. No model verdict
// substitutes for the caller's independent predicate.
export async function observePage(pageId,layers) {
  for(const source of ['native','web','ocr','image','vision']) {
    const evidence=await layers[source]?.();
    if(!evidence || evidence.status==='UNKNOWN')continue;
    if(!['MATCHED','MISMATCHED'].includes(evidence.status))throw TypeError('无效的页面识别状态');
    return {...evidence,pageId,source};
  }
  return {pageId,status:'UNKNOWN'};
}
