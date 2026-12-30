## flask.api.index#flask.Blueprint.before_request_funcs

before_request_funcs: t.Dict[AppOrBlueprintKey, t.List[BeforeRequestCallable]]  
A data structure of functions to call at the beginning of each request, in the format {scope: [functions]}. The scope key is the name of a blueprint the functions are active for, or None for all requests. To register a function, use the before_request() decorator. This data structure is internal. It should not be modified directly and its format may change at any time.