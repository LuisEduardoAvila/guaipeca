## flask.api.index#flask.Flask.update_template_context

update_template_context(context)  
Update the template context with some commonly used variables. This injects request, session, config and g into the template context as well as everything template context processors want to inject. Note that the as of Flask 0.6, the original values in the context will not be overridden if a context processor decides to return a value with the same key.  Parameters 
context (dict) – the context as a dictionary that is updated in place to add extra variables.  Return type 
None