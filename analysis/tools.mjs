export const businessTool={name:'query_business',description:'只读查询。用关键词检索需求、业务规则、设计、测试用例、本地 iOS/H5 源码、授权记录。按返回的相对 path 和 line 阅读上下文。correlated=false 的证据不属于已确认的当前运行。',inputSchema:{type:'object',properties:{scope:{type:'string',enum:['memory','requirements','rules','design','cases','ios','h5','network','logs','all']},keyword:{type:'string',maxLength:100},path:{type:'string'},line:{type:'integer',minimum:1}},required:['scope'],additionalProperties:false},annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false}};

export const designTool={name:'query_figma',description:'Read a linked Figma design only. Use its name from sources. Screenshot returns an image. Other modes return a sanitized excerpt; continue at next offset.',
  inputSchema:{type:'object',properties:{name:{type:'string',pattern:'^figma-[a-f0-9]{8}$'},mode:{type:'string',enum:['metadata','context','variables','screenshot']},offset:{type:'integer',minimum:0}},required:['name','mode'],additionalProperties:false},
  annotations:{readOnlyHint:true,destructiveHint:false,openWorldHint:false}};

// A borrowed device gets only the local source scopes of the read-only tool.
export const sourceScopes=['ios','h5','cases'];
export const sourceTool={...businessTool,description:'只读查询已授权的 iOS、H5 和用例源码。先按控件文案或类名查找，再用返回的相对 path 和 line 读取上下文。',
  inputSchema:{...businessTool.inputSchema,properties:{...businessTool.inputSchema.properties,scope:{type:'string',enum:sourceScopes}}}};
