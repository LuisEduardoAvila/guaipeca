## flask.api.index#flask.Flask.create_global_jinja_loader

create_global_jinja_loader()  
Creates the loader for the Jinja2 environment. Can be used to override just the loader and keeping the rest unchanged. It’s discouraged to override this function. Instead one should override the jinja_loader() function instead. The global loader dispatches between the loaders of the application and the individual blueprints.  Changelog New in version 0.7.   Return type 
flask.templating.DispatchingJinjaLoader