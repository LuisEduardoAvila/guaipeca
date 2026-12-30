## flask.api.index#flask._request_ctx_stack

flask._request_ctx_stack  
The internal LocalStack that holds RequestContext instances. Typically, the request and session proxies should be accessed instead of the stack. It may be useful to access the stack in extension code. The following attributes are always present on each layer of the stack:  
app 

the active Flask application.  
url_adapter 

the URL adapter that was used to match the request.  
request 

the current request object.  
session 

the active session object.  
g 

an object with all the attributes of the flask.g object.  
flashes 

an internal cache for the flashed messages.   Example usage: from flask import _request_ctx_stack

def get_session():
    ctx = _request_ctx_stack.top
    if ctx is not None:
        return ctx.session