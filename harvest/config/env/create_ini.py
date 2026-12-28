# -*- coding: utf-8 -*-
"""
Created on Mon Nov 15 11:23:32 2021

@author: NICE
"""

import os, configparser

config = configparser.ConfigParser(interpolation=None)

config["postgresql"] = {}
config["postgresql"]["db_env"] = "postgresql"
config["postgresql"]["host"] = "127.0.0.1"
config["postgresql"]["database"] = "harvest"
config["postgresql"]["user"] = "postgres"
config["postgresql"]["password"] = "postgres"
config["postgresql"]["port"] = "5433"

config["mongodb"] = {}
config["mongodb"]["db_env"] = "mongodb"
config["mongodb"]["host"] = "localhost"
config["mongodb"]["port"] = "27018"
config["mongodb"]["database"] = ""
config["mongodb"]["collection"] = ""


save_path = os.path.dirname(os.path.abspath(__file__))
# save_path = input("INSERT to SAVE PATH 'ini' file : ")

with open(os.path.join(save_path, 'database.ini'), 'w') as configfile:
    config.write(configfile)





