from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email.mime.text import MIMEText
from email import encoders
import smtplib
import create_GUI
from create_GUI import weapons_options, locations_options
import pandas as pd
from random import randrange
import random
from pathlib import Path
import numpy as np
from fpdf import FPDF
from fnmatch import fnmatch
import os
import pickle

image_dir = 'Images/'

def choose_the_murder(emails, locations, weapons, no_killers):
    murder = {'emails': '', 'location': '', 'weapon': ''}
    killers = []
    remaining_emails = emails
    for i in range(no_killers):
        random_email = remaining_emails[randrange(len(remaining_emails))]
        remaining_emails = list(set(remaining_emails) - set([random_email]))
        killers.append(random_email)

    random_location = locations[randrange(len(locations))]
    random_weapon = weapons[randrange(len(weapons))]
    remaining_weapons = list(set(weapons) - set([random_weapon]))
    remaining_locations = list(set(locations) - set([random_location]))
    murder['emails'] = killers
    murder['location'] = list(random_location)
    murder['weapon'] = list(random_weapon)
    
    remaining_items = {'emails': '', 'locations': '', 'weapons': ''}
    remaining_items['emails'] = remaining_emails
    remaining_items['locations'] = remaining_locations
    remaining_items['weapons'] = remaining_weapons
    
    all_items = {'emails': '', 'locations': '', 'weapons': ''}
    all_items['emails'] = emails
    all_items['locations'] = locations
    all_items['weapons'] = weapons
    return murder, remaining_items, all_items

def filter_substring(sublist, substring):
    return [item for item in sublist if substring not in item]

#TODO enters in mail stoppen!
def send_murder_emails(murder, murder_itemlist, weapons, emails, locations, murder_emails):
    dict_murderemails = {}
    for email_adress in murder['emails']:
        extra_info = murder_itemlist[0]

        extra_info_sub = filter_substring(extra_info, "@")

        # Some people will get additional info later
        info_later = False
        no_info = len(extra_info_sub)
        if no_info<3:
            info_later = True
        dict_murderemails[email_adress] = {
                                        'extra_info': extra_info, 'murder_emails':murder_emails, 'knowledge?':knowledge,
                                        'no_killers':no_killers, 'weapons':weapons, 'locations':locations, 'emails':emails,
                                        'info_later?':info_later
                                           }

        extra_info_str = ', '.join(extra_info_sub)
        del murder_itemlist[0]
        message = f'Gegroet inwoner van Loppersum, \
\n \n \
Jij bent een moordenaar! Zoek het wapen, je mede moordenaar(s) \
(er zijn in totaal {no_killers} moordenaar(s)) en de locatie zodat je de \
moord geheim kan houden! Wat jij verder nog weet, is dat de moord niet gepleegd wordt in/met/door: \n \
{extra_info_str}. \
\n \
Dit zijn alle wapens: \n \
{weapons} \n \
Dit zijn alle locaties: \n \
{locations} \n \
Dit zijn alle emails: \n \
{emails}. \n'
        if info_later:
            message_later= f'Op dit moment heb je nog maar {no_info} bijlages aan informatie dat je hebt en kan laten zien. \
Dit betekent dat je later nog een email krijgt met extra informatie. \n'
            message = message + message_later
        if knowledge == 'Ja':
            murder_emails_str = ', '.join(murder_emails)
            knowledge_info = f'Als moordenaar weet jij nog iets meer, namelijk alle moordenaars. Dit zijn alle moordenaars: {murder_emails_str}'
            message = message + knowledge_info
        attachments = [image_dir + s + '.pdf' for s in extra_info_sub]
        send_email(email_adress, message, attachments = attachments)
    return dict_murderemails
        
def send_detective_emails(remaining_items, other_itemlist, weapons, emails, locations, other_emails):
    dict_detectiveemails = {}
    for email_adress in other_emails:
        extra_info = other_itemlist[0]
        extra_info_sub = filter_substring(extra_info, "@")

        # Some people will get additional info later
        info_later = False
        no_info = len(extra_info_sub)
        if no_info<3:
            info_later = True

        dict_detectiveemails[email_adress] = {
            'extra_info': extra_info, 'no_killers':no_killers, 'weapons':weapons,
            'locations':locations, 'emails':emails, 'info_later?':info_later
            }
        extra_info_str = ', '.join(extra_info_sub)
        del other_itemlist[0]
        message = f'Gegroet inwoner van Loppersum, \
\n \n \
Jij bent geen moordenaar, zoek de {no_killers} moordenaar(s) in Loppersum! \
Verder moet je het wapen en de locatie weten om zo de moordenaar(s) te pakken! \
Wat jij verder nog weet, is dat de moord niet gepleegd is in/met/door: \n \
{extra_info_str}. \
\n \
Dit zijn alle wapens: \n \
{weapons} \n \
Dit zijn alle locaties: \n \
{locations} \n \
Dit zijn alle emails: \n \
{emails}. \n'
        if info_later:
            message_later = f'Op dit moment heb je nog maar {no_info} bijlages aan informatie dat je hebt en kan laten zien. \
Dit betekent dat je later nog een email krijgt met extra informatie. \n'
            message = message + message_later
        attachments = [image_dir +s + '.pdf' for s in extra_info_sub]
        send_email(email_adress, message, attachments = attachments)
    return dict_detectiveemails


def flatten(full_list):
    return sum(full_list, [])

def send_email(email_adress, message, attachments=[], subject_info=''):
    msg = MIMEMultipart()
    msg['From'] = "Moordspelinloppersum@hotmail.com"
    msg['To'] = email_adress
    if subject_info == '':
        msg['Subject'] = "Ben jij een moordenaar?"
    else:
        msg['Subject'] = subject_info
        
    
    s = smtplib.SMTP("smtp.office365.com", 587, timeout=120)

    msg.attach(MIMEText(message))
    
    if len(attachments) != 0:
        for path in attachments:
            part = MIMEBase('application', "octet-stream")
            with open(path, 'rb') as file:
                part.set_payload(file.read())
            encoders.encode_base64(part)
            part.add_header('Content-Disposition',
                            'attachment; filename={}'.format(Path(path).name))
            msg.attach(part)

    s.ehlo() # Hostname to send for this command defaults to the fully qualified domain name of the local host.
    s.starttls() #Puts connection to SMTP server in TLS mode
    s.ehlo()
    s.login('Moordspelinloppersum@hotmail.com', 'Wieisdedader?')
    
    s.sendmail("Moordspelinloppersum@hotmail.com", email_adress, msg.as_string())
    
    s.quit()

def extract_murder(murder_emails, murder_weapons, murder_location):
    df_murder = pd.DataFrame(columns = ['items'])
    for row in range(len(murder_emails)):
        df_murder.loc[len(df_murder), 'items'] = murder_emails[row]
    for row in range(len(murder_weapons)):
        df_murder.loc[len(df_murder), 'items'] = murder_weapons[row]
    df_murder.loc[len(df_murder), 'items'] = murder_location
    return df_murder

def save_murder(df_murder):
    df_emails = pd.DataFrame(emails)
    df_weapons = pd.DataFrame(weapons)
    df_locations = pd.DataFrame(locations)

    parent_dir = 'Secret/'
    Path(parent_dir).mkdir(parents=True, exist_ok=True)
    filepath = parent_dir +'/Secretinfo.xlsx'

    writer = pd.ExcelWriter(filepath, engine='xlsxwriter')
    df_murder.to_excel(writer, sheet_name='Murder')
    df_emails.to_excel(writer, sheet_name='Emails')
    df_weapons.to_excel(writer, sheet_name='Weapons')
    df_locations.to_excel(writer, sheet_name='Locations')
    writer.save()


def save_image(name, sentence):
    image_path = image_dir + name + '.pdf'
    Path(image_dir).mkdir(parents=True, exist_ok=True)
    pdf=FPDF()
    pdf.add_page()
    pdf.set_font('Courier', 'B', 15)
    pdf.cell(40,10, sentence)
    pdf.output(image_path, 'F')

def create_sentence(name):
    if name in weapons_options:
        sentence = 'Het moordwapen is niet ' + name
    elif name in locations_options:
        sentence = 'De locatie van de moord is niet de ' + name
    else:
        sentence = name + ' is niet de moordenaar'
    return sentence


def delete_files(directory, extension):
    """Deletes all files in a folder with a specific extension.
    This can be needed as tables/figures are not always overwritten letting old files still available in the output.
    Args:
        directory (string): The directory for which the files are deleted, example: '.\Output'.
        extension (string): The extension, which files are deleted, example: 'xlsx'.
        
    Returns:
        None
    """
    for dirpath, dirnames, filenames in os.walk(directory):
        for file in filenames:
            if fnmatch(file, '*.' + extension):
                os.remove(os.path.join(dirpath, file))

def save_dict_info(dict_murderemails, dict_detectiveemails):
    parent_dir = 'Secret/'
    with open(parent_dir+'dict_murder.pickle', 'wb') as handle:
        pickle.dump(dict_murderemails, handle, protocol=pickle.HIGHEST_PROTOCOL)
    with open(parent_dir+'dict_detective.pickle', 'wb') as handle:
        pickle.dump(dict_detectiveemails, handle, protocol=pickle.HIGHEST_PROTOCOL)

# Function to process each phrase and remove specified words
def process_phrase(phrase):
    words = phrase.split()
    return ' '.join(word for word in words if word not in words_to_remove)

def update_remaining_items(remaining_items, picked_items):
    updated_remaining_items = remaining_items.copy()

    # Remove items from 'emails' list that are present in 'picked_items'
    updated_remaining_items['emails'] = [email for email in remaining_items['emails'] if email not in picked_items]

    # Remove items from 'locations' list that are present in 'picked_items'
    updated_remaining_items['locations'] = [location for location in remaining_items['locations'] if location not in picked_items]

    # Remove items from 'weapons' list that are present in 'picked_items'
    updated_remaining_items['weapons'] = [weapon for weapon in remaining_items['weapons'] if weapon not in picked_items]

    return updated_remaining_items

def pick_items_with_emails(remaining_items, minimal_emails, maximal_emails):
    emails_list = remaining_items['emails']
    locations_list  = remaining_items['locations']
    weapons_list  = remaining_items['weapons']

    # Determine the number of emails to pick
    max_emails_to_pick = min(maximal_emails, len(emails_list))
    if max_emails_to_pick > 0:
        num_emails_to_pick = random.randint(max(minimal_emails, max((3 - len(locations_list) - len(weapons_list)), 0)), max_emails_to_pick)
    else:
        num_emails_to_pick = 0
    # Determine the number of locations and weapons to pick
    #TODO below is not totally random, the last person has now higher change of a locations over weapons compared to the rest
    max_locations_to_pick = min(3 - num_emails_to_pick, len(locations_list))
    if max_locations_to_pick > 0:
        num_locations_to_pick = random.randint(max((3 - len(emails_list) - len(weapons_list)), 0), max_locations_to_pick)
    else:
        num_locations_to_pick = 0
    num_weapons_to_pick = 3 - num_emails_to_pick - num_locations_to_pick

    # Randomly pick items from each list
    selected_emails = random.sample(emails_list, num_emails_to_pick)
    selected_locations = random.sample(locations_list, num_locations_to_pick)
    selected_weapons = random.sample(weapons_list, num_weapons_to_pick)

    # Combine the selections into a single list
    picked_items = selected_emails + selected_locations + selected_weapons
    remaining_items = update_remaining_items(remaining_items, picked_items)

    return picked_items, remaining_items

def change_remaining_emails(other_itemlist, murder_itemlist, remaining_items, 
                            maximal_emails_mur, maximal_emails_other, weapons_options, murder
                            ):
    for email in remaining_items['emails']:
        murder_weapons = murder['weapon']
        other_weapons = list(set(weapons_options) - set(murder_weapons))

        need_to_replace_email = True
        while need_to_replace_email:
            contiune_search = True
            while contiune_search:
                random_item = random.choice(other_weapons)
                selected_weapon_present = any(random_item in sublist for sublist in (other_itemlist+murder_itemlist))
                contiune_search = not selected_weapon_present

            for sublist in other_itemlist:
                if random_item in sublist:
                    count_emails = sum('@' in string for string in sublist)
                    if count_emails < maximal_emails_other:
                        index = sublist.index(random_item)
                        sublist[index] = email
                        need_to_replace_email = False


            for sublist in murder_itemlist:
                if random_item in sublist:
                    count_emails = sum('@' in string for string in sublist)
                    if count_emails < maximal_emails_mur:
                        index = sublist.index(random_item)
                        sublist[index] = email
                        need_to_replace_email = False
                
        #Update remaining_items:
        remaining_items['emails'].remove(email)
        remaining_items['weapons'].append(random_item)
        murder['weapon'].append(random_item)
    return other_itemlist, murder_itemlist, remaining_items, murder

def change_remaining_locations(other_itemlist, murder_itemlist, remaining_items, weapons_options, murder):
    for loca in remaining_items['locations']:
        murder_weapons = murder['weapon']
        other_weapons = list(set(weapons_options) - set(murder_weapons))

        contiune_search = True
        while contiune_search:
            random_item = random.choice(other_weapons)
            selected_weapon_present = any(random_item in sublist for sublist in (other_itemlist+murder_itemlist))
            contiune_search = not selected_weapon_present

        for sublist in other_itemlist:
            if random_item in sublist:
                index = sublist.index(random_item)
                sublist[index] = loca

        for sublist in murder_itemlist:
            if random_item in sublist:
                index = sublist.index(random_item)
                sublist[index] = loca
                
        #Update remaining_items:
        remaining_items['locations'].remove(loca)
        remaining_items['weapons'].append(random_item)
        murder['weapon'].append(random_item)
    return other_itemlist, murder_itemlist, remaining_items, murder

def convert_to_list_if_string(variable):
    if isinstance(variable, str):
        return [variable]
    else:
        return variable

# The following code will only be executed when this file is run directly, not when imported as a module
if __name__ == "__main__":
    delete_files(image_dir, 'pdf')
    delete_files('Secret/', 'pickle')
    delete_files('Secret/', 'xlsx')

    gui_input = create_GUI.gui_input()
    if (gui_input['event'] == 'Submit') and (gui_input['exception'] == 'None'):
        emails_all = gui_input['emails'].split('\n')
        emails = list(filter(None, emails_all)) 
        locations = gui_input['locations']
        weapons = gui_input['weapons']
        
        # Create a new list without the specified words
        # Words to be removed
        words_to_remove = ['de', 'het', 'een']
        weapons_filt = [process_phrase(phrase) for phrase in weapons]
        
        min_no_killers = int(gui_input['min_no_killers'])
        max_no_killers = int(gui_input['max_no_killers'])
        knowledge = gui_input['knowledge']
        minimal_emails_mur = int(gui_input['min_emails_mur'])
        maximal_emails_mur = int(gui_input['max_emails_mur'])
        minimal_emails_other = int(gui_input['min_emails_other'])
        maximal_emails_other = int(gui_input['max_emails_other'])

    no_killers = random.randint(min_no_killers, max_no_killers)
    murder, remaining_items, all_items = choose_the_murder(emails, locations, weapons, no_killers)
    other_emails = list(set(emails) - set(murder['emails']))
    murder_emails = murder['emails']
    murder_weapon = murder['weapon']
    murder_location = murder['location']

    all_pdfs_names = flatten(list(all_items.values()))
    for name in all_pdfs_names:
        sentence = create_sentence(name)
        save_image(name, sentence)

    murder_itemlist = []
    other_itemlist = []
    for i in range(0, no_killers):
        picked_items, remaining_items = pick_items_with_emails(remaining_items, minimal_emails_mur, maximal_emails_mur)
        murder_itemlist.append(picked_items)
    
    nr_others = len(emails) - no_killers
    for i in range(0, nr_others):
        picked_items, remaining_items = pick_items_with_emails(remaining_items, minimal_emails_other, maximal_emails_other)
        other_itemlist.append(picked_items)

    #TODO if there are emails or locations left, than change these randomly for a weapon. But keep in mind that minimal_emails_mur/max /other are still valid
    other_itemlist, murder_itemlist, remaining_items, murder = change_remaining_emails(
        other_itemlist, murder_itemlist, remaining_items,
        maximal_emails_mur, maximal_emails_other, weapons_options, murder
        )
    other_itemlist, murder_itemlist, remaining_items, murder = change_remaining_locations(
        other_itemlist, murder_itemlist, remaining_items, weapons_options, murder
        )
    
    emails_str = ', '.join(emails)
    locations_str = ', '.join(locations)
    weapons_str = ', '.join(weapons_filt)
    
    dict_murderemails = send_murder_emails(murder, murder_itemlist, weapons_str, emails_str, locations_str, murder_emails)
    dict_detectiveemails = send_detective_emails(remaining_items, other_itemlist, weapons_str, emails_str, locations_str, other_emails)
    
    already_murder_weapons = convert_to_list_if_string(murder['weapon'])
    added_murder_weapons = convert_to_list_if_string(remaining_items['weapons'])
    murder_weapons = already_murder_weapons + added_murder_weapons
    df_murder = extract_murder(murder_emails, murder_weapons, murder_location)
    save_murder(df_murder)
    save_dict_info(dict_murderemails, dict_detectiveemails)

