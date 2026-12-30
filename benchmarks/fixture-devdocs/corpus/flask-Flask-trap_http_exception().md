## flask.api.index#flask.Flask.trap_http_exception

trap_http_exception(e)  
Checks if an HTTP exception should be trapped or not. By default this will return False for all exceptions except for a bad request key error if TRAP_BAD_REQUEST_ERRORS is set to True. It also returns True if TRAP_HTTP_EXCEPTIONS is set to True. This is called for all HTTP exceptions raised by a view function. If it returns True for any exception the error handler for this exception is not called and it shows up as regular exception in the traceback. This is helpful for debugging implicitly raised HTTP exceptions.  Changelog Changed in version 1.0: Bad request errors are not trapped by default in debug mode.   New in version 0.8.   Parameters 
e (Exception) –   Return type 
bool