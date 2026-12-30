## flask.api.index#flask.cli.FlaskGroup

class flask.cli.FlaskGroup(add_default_commands=True, create_app=None, add_version_option=True, load_dotenv=True, set_debug_flag=True, **extra)  
Special subclass of the AppGroup group that supports loading more commands from the configured Flask app. Normally a developer does not have to interface with this class but there are some very advanced use cases for which it makes sense to create an instance of this. see Custom Scripts.  Parameters 
 
add_default_commands – if this is True then the default run and shell commands will be added. 
add_version_option – adds the --version option. 
create_app – an optional callback that is passed the script info and returns the loaded app. 
load_dotenv – Load the nearest .env and .flaskenv files to set environment variables. Will also change the working directory to the directory containing the first file found. 
set_debug_flag – Set the app’s debug flag based on the active environment     Changelog Changed in version 1.0: If installed, python-dotenv will be used to load environment variables from .env and .flaskenv files.   
get_command(ctx, name)  
Given a context and a command name, this returns a Command object if it exists or returns None. 
  
list_commands(ctx)  
Returns a list of subcommand names in the order they should appear. 
  
main(*args, **kwargs)  
This is the way to invoke a script with all the bells and whistles as a command line application. This will always terminate the application after a call. If this is not wanted, SystemExit needs to be caught. This method is also available by directly calling the instance of a Command.  Parameters 
 
args – the arguments that should be used for parsing. If not provided, sys.argv[1:] is used. 
prog_name – the program name that should be used. By default the program name is constructed by taking the file name from sys.argv[0]. 
complete_var – the environment variable that controls the bash completion support. The default is "_<prog_name>_COMPLETE" with prog_name in uppercase. 
standalone_mode – the default behavior is to invoke the script in standalone mode. Click will then handle exceptions and convert them into error messages and the function will never return but shut down the interpreter. If this is set to False they will be propagated to the caller and the return value of this function is the return value of invoke(). 
extra – extra keyword arguments are forwarded to the context constructor. See Context for more information.     Changed in version 8.0: When taking arguments from sys.argv on Windows, glob patterns, user dir, and env vars are expanded.   Changed in version 3.0: Added the standalone_mode parameter.