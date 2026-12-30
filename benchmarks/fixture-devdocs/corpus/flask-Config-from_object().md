## flask.api.index#flask.Config.from_object

from_object(obj)  
Updates the values from the given object. An object can be of one of the following two types:  a string: in this case the object with that name will be imported an actual object reference: that object is used directly  Objects are usually either modules or classes. from_object() loads only the uppercase attributes of the module/class. A dict object will not work with from_object() because the keys of a dict are not attributes of the dict class. Example of module-based configuration: app.config.from_object('yourapplication.default_config')
from yourapplication import default_config
app.config.from_object(default_config)
 Nothing is done to the object before loading. If the object is a class and has @property attributes, it needs to be instantiated before being passed to this method. You should not use this function to load the actual configuration but rather configuration defaults. The actual config should be loaded with from_pyfile() and ideally from a location not within the package because the package might be installed system wide. See Development / Production for an example of class-based configuration using from_object().  Parameters 
obj (Union[object, str]) – an import name or object  Return type 
None