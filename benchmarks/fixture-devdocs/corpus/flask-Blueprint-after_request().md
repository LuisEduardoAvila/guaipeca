## flask.api.index#flask.Blueprint.after_request

after_request(f)  
Register a function to run after each request to this object. The function is called with the response object, and must return a response object. This allows the functions to modify or replace the response before it is sent. If a function raises an exception, any remaining after_request functions will not be called. Therefore, this should not be used for actions that must execute, such as to close resources. Use teardown_request() for that.  Parameters 
f (Callable[[Response], Response]) –   Return type 
Callable[[Response], Response]