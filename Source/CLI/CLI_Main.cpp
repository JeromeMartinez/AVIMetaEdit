// AVI MetaEdit CLI - A Command Line Interface for AVI MetaEdit
//
// This code was created in 2010 for the Library of Congress and the
// other federal government agencies participating in the Federal Agencies
// Digitization Guidelines Initiative and it is in the public domain.
//
//+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++
//+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++

//---------------------------------------------------------------------------
#include <iostream>
#include <vector>
#include <algorithm>
#ifdef __BORLANDC__
    #pragma hdrstop
#endif
//---------------------------------------------------------------------------

//---------------------------------------------------------------------------
#include "CLI/CommandLine_Parser.h"
#include "CLI/CLI_Help.h"
#include "Common/Core.h"
#ifdef _WIN32
    #include <fcntl.h>
    #include <io.h>
    #include <stdio.h>
#endif //_WIN32
using namespace std;
//---------------------------------------------------------------------------

//---------------------------------------------------------------------------
extern ZtringList In_Core_File_List;
//---------------------------------------------------------------------------

//***************************************************************************
// Main
//***************************************************************************

int main(int argc, char* argv[])
{
    //Localisation
    setlocale(LC_ALL, """""");

    //Configure core
    Core C;

    //Retrieve command line (mainly for Unicode) and parse it
    ZtringList Files;
    for (int Pos=1; Pos<argc; Pos++)
    {
        //First part of argument (before "=") should be case insensitive
        string Argument(argv[Pos]);
        size_t Egal_Pos=Argument.find(__T('='));
        if (Egal_Pos==string::npos)
            Egal_Pos=Argument.size();
        transform(Argument.begin(), Argument.begin()+Egal_Pos, Argument.begin(), (int(*)(int))tolower); //(int(*)(int)) is a patch for unix
        int Return=Parse (C, Argument);
        if (Return>=0)
            return Return; //no more tasks to do
        if (Return==-1)
            Files.push_back(argv[Pos]);
    }
     
    //Parsing
    C.Menu_File_Open_Files_Begin();
    for (size_t Pos=0; Pos<In_Core_File_List.size(); Pos++)
        if (C.Menu_File_Import_Core(In_Core_File_List[Pos])<0)
        {
            //Errors
            std::cerr<<C.Text_stderr.str()<<std::endl;
            std::cerr<<"Correct errors before trying again"<<std::endl;
            return 1; //Stopping on error is requested
        }
    for (size_t Pos=0; Pos<Files.size(); Pos++)
        C.Menu_File_Open_Files_Continue(Files[Pos]);

    //If no filenames (and no options with filenames)
    if (C.Menu_File_Open_Files_Open_Get()==0)
    {
        if (!C.Text_stderr.str().empty())
            std::cerr<<C.Text_stderr.str()<<std::endl;
        std::cout<<Help_Nothing();
        return 1;
    }

    //Batch
    C.Batch_Enabled=true;
    if (C.Menu_File_Open_Files_Finish()==0)
    {
        //Errors
        std::cerr<<C.Text_stderr.str()<<std::endl;
        std::cerr<<"Correct errors before trying again"<<std::endl;
        return 1;
    }

    #ifdef _WIN32
        //CSV already has its own line separators, they must not be converted
        if (C.Out_Tech_cout || C.Out_Core_cout)
            _setmode(_fileno(stdout), _O_BINARY);
    #endif //_WIN32

    //Technical
    if (C.Out_Tech_cout)
        std::cout<<C.Technical_Get()<<std::endl;

    //Core
    if (C.Out_Core_cout)
        std::cout<<C.Core_Get()<<std::endl;

    //Core
    if (C.Out_Trace_cout)
        std::cout<<C.Output_Trace_Get()<<std::endl;

    //Log and errors
    if (C.Out_Log_cout)
        std::cout<<C.Text_stdall.str()<<std::endl;
    else
        std::cerr<<C.Text_stderr.str()<<std::endl;

    //Output may be redirected to a file
    std::cout.flush();
    if (!std::cout)
    {
        std::cerr<<"Can not write to the standard output, disk may be full"<<std::endl;
        return 1;
    }

    return C.Text_stderr.str().empty()?0:1; //Including errors ignored due to --continue-errors
}
//---------------------------------------------------------------------------

